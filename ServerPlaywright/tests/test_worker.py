from __future__ import annotations

import json
import os
from pathlib import Path

# Make the Server/ tree importable without installing the project.
ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
import sys

sys.path.insert(0, str(ROOT))

from worker.config import Config
from worker.playwright_browser import PlaywrightBrowserClient
from worker.prsocial import PrSocialClient


def _config(tmp_path: Path) -> Config:
    return Config(
        account_name="whatifaioffic",
        ig_username="whatifaioffic",
        opencli_context_id="vpat2627",
        api_token="test-token",
        service_id=1,
        count=1,
        unlimited=False,
        chrome_bin="google-chrome",
        chrome_user_data_dir=str(tmp_path / "profiles" / "whatifaioffic"),
        chrome_profile_directory="Default",
        display=":99",
        xvfb_screen="1280x900x24",
        start_vnc=False,
        novnc_password="",
        opencli_bin="opencli",
        opencli_timeout=30,
        opencli_nav_timeout=90,
        headless=False,
        browser_backend="playwright",
    )


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def request(self, method, url, params=None, json=None, timeout=None):
        self.calls.append((method, url, params, json))
        return FakeResponse(self.payload)


def test_single_order_response_shape_is_normalized():
    client = PrSocialClient("tok")
    client._session = FakeSession(
        {
            "response": {
                "id": 123,
                "url": "https://www.instagram.com/example/",
                "account": "whatifaioffic",
                "reward": 0.00144,
            }
        }
    )
    order = client.get_order_single(1, "whatifaioffic")
    assert order is not None
    assert order["order_id"] == 123
    assert order["requested_account"] == "whatifaioffic"


def test_single_order_without_account_is_pinned_to_requester():
    client = PrSocialClient("tok")
    client._session = FakeSession(
        {
            "response": {
                "id": 124,
                "url": "https://www.instagram.com/example2/",
                "reward": 0.00144,
            }
        }
    )
    order = client.get_order_single(1, "rafizay0")
    assert order is not None
    assert order["requested_account"] == "rafizay0"
    assert order["account"] == "rafizay0"


def test_config_defaults_are_single_account_worker(tmp_path):
    old = {k: os.environ.get(k) for k in list(os.environ)}
    try:
        os.environ.update(
            {
                "ACCOUNT_NAME": "whatifaioffic",
                "IG_USERNAME": "@whatifaioffic",
                "OPENCLI_CONTEXT_ID": "vpat2627",
                "PRSOCIAL_API_TOKEN": "test-token",
                "SERVICE_ID": "1",
                "COUNT": "2",
                "UNLIMITED": "false",
                "CHROME_USER_DATA_DIR": str(tmp_path / "profile"),
                "CHROME_PROFILE_DIRECTORY": "Profile 18",
            }
        )
        cfg = Config.from_env()
        cfg.validate()
        assert cfg.ig_username == "whatifaioffic"
        assert cfg.count == 2
        assert not cfg.unlimited
        assert cfg.chrome_profile_directory == "Profile 18"
    finally:
        os.environ.clear()
        os.environ.update({k: v for k, v in old.items() if v is not None})


def test_pending_assignment_persistence_shape(tmp_path, monkeypatch):
    data_dir = tmp_path / "work"
    monkeypatch.setenv("WORKER_DATA_DIR", str(data_dir))
    # Import after env setup so module-level paths point at the temp tree.
    import importlib
    import worker.main as main

    main = importlib.reload(main)
    store = main.PendingStore()
    cfg = _config(tmp_path)
    order = {
        "order_id": 999,
        "account": "whatifaioffic",
        "requested_account": "whatifaioffic",
        "url": "https://www.instagram.com/example/",
        "action": "follow",
        "service_id": 1,
    }
    store.add(cfg, order)
    saved = json.loads(main.PENDING_PATH.read_text(encoding="utf-8"))
    assert saved["999"]["url"] == "https://www.instagram.com/example/"
    store.remove(999)
    assert json.loads(main.PENDING_PATH.read_text(encoding="utf-8")) == {}


class _FakeLocator:
    def __init__(self, text="", click_result=None):
        self._text = text
        self.clicked = False
        self._click_result = click_result

    def count(self):
        return 1

    @property
    def first(self):
        return self

    def nth(self, idx):
        return self

    def inner_text(self, timeout=None):
        return self._text

    def scroll_into_view_if_needed(self, timeout=None):
        return None

    def click(self, timeout=None):
        self.clicked = True
        if self._click_result is not None:
            self._text = self._click_result


class _FakeHeaderLocator(_FakeLocator):
    pass


class _FakePage:
    def __init__(self):
        self.url = "https://www.instagram.com/example/"
        self.header = _FakeHeaderLocator("example\nFollow")
        self.follow_button = _FakeLocator("Follow", click_result="Following")

    def locator(self, selector):
        if selector == "header":
            return self.header
        if selector == "header button":
            loc = _FakeLocator()
            loc.count = lambda: 1
            loc.nth = lambda _idx: self.follow_button
            return loc
        if selector in {'[aria-label="Like"]', '[aria-label="Unlike"]', '[aria-label="Liked"]'}:
            loc = _FakeLocator()
            loc.count = lambda: 0
            return loc
        loc = _FakeLocator("body text")
        return loc

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def wait_for_timeout(self, ms):
        return None

    def evaluate(self, script):
        return "Like Comment"


def test_playwright_follow_click_and_verify_with_fake_page(tmp_path):
    cfg = _config(tmp_path)
    client = PlaywrightBrowserClient(cfg, lambda _msg: None)
    page = _FakePage()
    client._page = page
    client._context = object()

    assert client._header_follow_button() is not None
    assert client.click_follow() is True
    assert page.follow_button.clicked is True
