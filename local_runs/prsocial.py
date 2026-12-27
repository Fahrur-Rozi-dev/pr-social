"""pr.social Worker API client (stdlib only, requests optional)."""
import json
import urllib.error
import urllib.parse
import urllib.request

try:
    import requests
except Exception:  # pragma: no cover - requests is present in the supported env
    requests = None  # type: ignore

API_BASE = "https://api.pr.social/api/v1"


def api_call(token: str, method: str, path: str, params: dict | None = None,
             body: dict | None = None, timeout: int = 30) -> dict:
    q = {"api_token": token}
    if params:
        q.update(params)
    url = f"{API_BASE}{path}"
    if requests is not None:
        try:
            resp = requests.request(method, url, params=q, json=body,
                                    headers={"Content-Type": "application/json"},
                                    timeout=timeout)
            try:
                return resp.json()
            except Exception:
                return {"error": f"http_{resp.status_code}"}
        except Exception as e:
            return {"error": f"request_failed: {e}"}
    # Fallback: urllib defaults to a Python-urllib User-Agent, which the API
    # gateway rejects (Cloudflare 1010) — send a browser UA instead.
    full_url = url + "?" + urllib.parse.urlencode(q)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url=full_url, data=data, method=method, headers={
        "Content-Type": "application/json",
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return {"error": f"http_{e.code}"}
    except Exception as e:
        return {"error": f"request_failed: {e}"}


def api_accounts(token: str) -> list[dict]:
    r = api_call(token, "GET", "/accounts", {"page": 1, "limit": 100})
    return r.get("accounts", []) if isinstance(r, dict) else []


def api_link_account(token: str, ig_username: str) -> dict:
    """Link a not-yet-linked IG account to this key (POST /accounts/add)."""
    return api_call(token, "POST", "/accounts/add",
                    body={"platform": "instagram", "usernames": [ig_username]})


def api_services(token: str) -> list[dict]:
    r = api_call(token, "GET", "/services")
    return r.get("services", []) if isinstance(r, dict) else []
