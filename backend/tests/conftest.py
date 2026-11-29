"""单测公共夹具：禁网、隔离路由状态、内存库与隔离应用。"""
import os

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.models.entities  # noqa: F401
from app.core.database import Base

# 单测进程不自动导入样板课：启动钩子会往开发库写课程，测试不该有这种副作用
os.environ["ZHIMAI_NO_BUNDLE_IMPORT"] = "1"


@pytest.fixture(autouse=True)
def _block_network(request, monkeypatch):
    """单测禁网：本地 .env 配了真实 key，任何用例都不得意外产生付费调用。

    屏蔽 httpx 的真实网络传输（FastAPI TestClient 走自己的内存传输，不受影响）；
    标记了 `real` 的用例才放行。
    """
    if request.node.get_closest_marker("real"):
        return

    def _blocked_sync(self, req):
        raise httpx.ConnectError("unit tests: network disabled")

    async def _blocked_async(self, req):
        raise httpx.ConnectError("unit tests: network disabled")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _blocked_sync)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _blocked_async)


@pytest.fixture(autouse=True)
def _reset_routing_state():
    """路由档位的云端熔断与降级记录是进程内全局状态，用例之间必须清干净（默认档位是混合）。"""
    from app.services import llm

    llm.reset_routing_state()
    yield
    llm.reset_routing_state()


def _memory_engine():
    return create_engine("sqlite://", connect_args={"check_same_thread": False})


@pytest.fixture
def db():
    """内存库 + 独立 session（不接应用，纯逻辑用例用）。"""
    engine = _memory_engine()
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = S()
    yield session
    session.close()


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    """临时文件库 + 把应用的 SessionLocal 指过去：API 级用例与开发库完全隔离。"""
    from fastapi.testclient import TestClient

    engine = create_engine(
        f"sqlite:///{(tmp_path / 'test.db').as_posix()}", connect_args={"check_same_thread": False}
    )
    S = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr("app.core.database.SessionLocal", S)
    monkeypatch.setattr("app.pipeline.runner.SessionLocal", S)
    monkeypatch.setattr("app.main.init_db", lambda: None)  # 启动钩子不碰开发库
    monkeypatch.setattr("app.main.import_sample_bundles", lambda: None)
    monkeypatch.setattr("app.api.courses.DATA_DIR", tmp_path / "data")  # 课程数据目录也隔离
    Base.metadata.create_all(engine)

    from app.main import app

    with TestClient(app) as client:
        yield client, S
