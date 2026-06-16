import httpx
import pytest

from invoiceiq.config import Settings
from invoiceiq.context import build_ctx


class FakeOcr:
    def recognize(self, image):
        return "", 0.0


@pytest.fixture
def ctx(tmp_path):
    s = Settings(database_url=f"sqlite:///{tmp_path}/t.db", data_dir=str(tmp_path),
                 webhook_backoff_base=0.0)
    return build_ctx(s, ocr=FakeOcr())


@pytest.fixture
def client(ctx, monkeypatch):
    from fastapi.testclient import TestClient

    from invoiceiq import api

    monkeypatch.setattr(api, "_ctx", ctx)
    return TestClient(api.app)


def mock_transport(statuses, seen):
    it = iter(statuses)

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(next(it, 200))

    return httpx.MockTransport(h)
