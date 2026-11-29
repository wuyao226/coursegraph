"""golden set 评测器单测 + 引文属实闸门扩展。"""
from app.pipeline.gate import check_citations, extract_quotes, validate_section_map
from app.schemas.pipeline import MapNode, SourceRef


class TestExtractQuotes:
    def test_chinese_quotes(self):
        text = "教材说「TCP 是面向连接的协议」并强调可靠性"
        assert extract_quotes(text) == ["TCP 是面向连接的协议"]

    def test_english_quotes(self):
        assert extract_quotes('所谓 “reliable delivery” 即可靠交付') == ["reliable delivery"]

    def test_short_marks_ignored(self):
        assert extract_quotes("把「连接」这个词圈出来") == []


class TestCitationGate:
    TB = "--- [PAGE 214] ---\nTCP 是面向连接的、可靠的传输层协议。\n"

    def _n(self, content=""):
        return MapNode(
            title="TCP特点", kind="point", content=content,
            sources=[SourceRef(type="textbook", chapter="第3章", start_page=214)],
        )

    def test_true_quote_passes(self):
        errs, need = check_citations(self._n('定义为「TCP 是面向连接的、可靠的传输层协议。」'), self.TB, "x")
        assert errs == [] and not need

    def test_fake_quote_blocks(self):
        errs, need = check_citations(self._n('教材指出「UDP 是面向连接的协议」'), self.TB, "x")
        assert any("引文不属实" in e for e in errs)

    def test_fake_quote_blocks_via_section(self):
        errs = validate_section_map(
            [self._n('「这句话教材里没有」')], {1}, 221, self.TB
        )
        assert any("引文不属实" in e for e in errs)

    def test_unrelated_paraphrase_flags_audit(self):
        needs: list[str] = []
        errs = validate_section_map(
            [self._n(content="量子纠缠的薛定谔方程描述了波函数的演化过程及其统计诠释")],
            {1}, 221, self.TB, needs,
        )
        assert errs == []                    # 不硬阻塞
        assert needs                          # 但标记语义审计复核


class TestGoldenEvaluator:
    def test_alignment_hit_and_miss(self):
        from app.quality.golden import GoldenSection, eval_alignment

        golden = [
            GoldenSection("3.1 UDP", [2, 3], 200, 201),
            GoldenSection("3.2 TCP", [4, 5, 6], 214, 216),
        ]
        actual = [
            ("3.1 UDP", [2, 3], 200, 201),          # 精确命中
            ("3.2 TCP连接", [4, 5, 6], 214, 220),    # 区间宽但重叠率≥0.5 → 命中
        ]
        r = eval_alignment(golden, actual)
        assert r.hits == 2 and r.passed

        r2 = eval_alignment(golden, [actual[0], ("错误的节", [4, 5], 10, 12)])
        assert r2.hits == 1 and not r2.passed

    def test_citation_tolerance(self):
        from app.quality.golden import GoldenCitation, eval_citations

        golden = [
            GoldenCitation("UDP特点", 200),
            GoldenCitation("TCP三次握手", 215),
            GoldenCitation("TCP四次挥手", 216),
        ]
        nodes = [
            ("UDP特点", [200]),
            ("TCP三次握手", [216]),     # ±1 命中
            ("TCP四次挥手", [205]),     # 超差 miss
        ]
        r = eval_citations(golden, nodes)
        assert r.hits == 2 and r.total == 3
        assert not r.passed  # 2/3 = 66% < 95%

    def test_citation_fuzzy_title(self):
        from app.quality.golden import GoldenCitation, eval_citations

        r = eval_citations([GoldenCitation("UDP特点", 200)], [("UDP特点与首部格式", [200])])
        assert r.hits == 1
