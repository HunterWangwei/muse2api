"""Round 2 (v1.21.2) regression tests: store.py bool/invalid int guards."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from store import Store  # noqa: E402


def _make_store(tmp: str) -> Store:
    data = Path(tmp) / "data"
    (data / "media").mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(
        base_dir=tmp,
        data_dir=str(data),
        media_dir=str(data / "media"),
        download_dir=str(data / "downloads"),
        accounts_file=str(data / "accounts.json"),
        tasks_file=str(data / "tasks.json"),
        max_tasks=500,
    )
    return Store(cfg)


def test_store_apikey_maintenance_and_task_bool_guards():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        k = st.add_api_key("k1", "m2a_k1_secret", rpm_limit=10, daily_limit=20, credit_limit=50)
        kid = k["id"]

        # update_api_key must not turn bool/bad strings into 1 or crash
        u = st.update_api_key(kid, rpm_limit=True, daily_limit="bad", monthly_limit=False,
                              total_limit=float("nan"), max_concurrency=True, credit_limit="oops", expires_at=True)
        assert u is not None
        assert u["rpm_limit"] == 10
        assert u["daily_limit"] == 20
        assert u["monthly_limit"] == 0
        assert u["total_limit"] == 0
        assert u["max_concurrency"] == 0
        assert u["credit_limit"] == 50
        assert u["expires_at"] is None

        # topup_api_key_credits rejects bool/bad strings safely
        t = st.topup_api_key_credits(kid, add_credits=True, extend_days="bad")
        assert t is not None and t["credit_limit"] == 50 and t["expires_at"] is None

        # save_maintenance ignores bool and overflow floats
        base_m = st.save_maintenance({"keepalive_interval_min": 30, "daily_digest_hour": 9,
                                      "proxy_auto_disable_threshold": 5, "chat_cache_ttl": 120,
                                      "credit_weights": {"chat": 2, "image": 6, "video": 25}})
        after_m = st.save_maintenance({"keepalive_interval_min": True, "daily_digest_hour": False,
                                       "proxy_auto_disable_threshold": True, "chat_cache_ttl": True,
                                       "credit_weights": {"chat": True, "image": float("inf"), "video": False}})
        assert after_m["keepalive_interval_min"] == 30
        assert after_m["daily_digest_hour"] == 9
        assert after_m["proxy_auto_disable_threshold"] == 5
        assert after_m["chat_cache_ttl"] == 120
        assert after_m["credit_weights"] == base_m["credit_weights"]

        # list_tasks / clear_tasks tolerate bool/bad values
        t1 = st.create_task("image", "p1")
        st.update_task(t1["id"], status="completed")
        assert len(st.list_tasks(limit=True)) == 1
        assert st.clear_tasks(keep=True) == 1
    print("PASS: store.py update_api_key, topup_api_key_credits, save_maintenance & tasks bool/int safety")


if __name__ == "__main__":
    test_store_apikey_maintenance_and_task_bool_guards()
    print("ALL v1.21.2 ROUND 2 TESTS PASSED")
