"""Round 2 (v1.21.1) regression tests: config.py, store.py & generation_timing.py."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
from generation_timing import TaskTiming  # noqa: E402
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


def test_config_export_dotenv_and_login_import_bounds():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        env_file = Path(tmp) / ".env"
        env_file.write_text("export MUSE2API_TEST_EXPORT_VAR='hello_export'\nMUSE2API_TEST_PLAIN=ok\n", encoding="utf-8")
        with patch.dict(os.environ, {"MUSE2API_HOME": tmp}, clear=False):
            os.environ.pop("MUSE2API_TEST_EXPORT_VAR", None)
            os.environ.pop("MUSE2API_TEST_PLAIN", None)
            cfg_mod._load_dotenv()
            assert os.environ.get("MUSE2API_TEST_EXPORT_VAR") == "hello_export"
            assert os.environ.get("MUSE2API_TEST_PLAIN") == "ok"

    with patch.dict(os.environ, {"MUSE2API_LOGIN_IMPORT_MAX_SESSIONS": "99", "MUSE2API_LOGIN_IMPORT_TTL": "10"}, clear=False):
        c_hi = cfg_mod.Config()
        assert c_hi.login_import_max_sessions == 4
        assert c_hi.login_import_ttl == 60
    with patch.dict(os.environ, {"MUSE2API_LOGIN_IMPORT_MAX_SESSIONS": "0", "MUSE2API_LOGIN_IMPORT_TTL": "9999"}, clear=False):
        c_lo = cfg_mod.Config()
        assert c_lo.login_import_max_sessions == 1
        assert c_lo.login_import_ttl == 900
    print("PASS: config.py export .env parsing & login_import bounds")


def test_store_backup_analytics_and_node_weight_hardening():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        st.add_proxy("existing", {"server": "http://127.0.0.1:8080"})
        before = st.list_proxies()
        # Non-dict proxy in backup must fail atomically without mutating store
        bad_bundle = {
            "format": "muse2api-backup-v1",
            "include_secrets": True,
            "proxies": [{"id": "px_bad", "name": "bad", "proxy": "http://not-a-dict"}],
        }
        try:
            st.import_backup(bad_bundle, mode="merge")
            raise AssertionError("expected ValueError for non-dict proxies.proxy")
        except ValueError as exc:
            assert "对象" in str(exc)
        assert st.list_proxies() == before

        # api_keys.key whitespace stripped during import_backup
        key_bundle = {
            "format": "muse2api-backup-v1",
            "include_secrets": True,
            "api_keys": [{"id": "k_trim", "name": "Trim", "key": "  m2a_trimmed_123  "}],
        }
        st.import_backup(key_bundle, mode="merge")
        loaded_k = st.get_api_key("k_trim")
        assert loaded_k is not None and loaded_k["key"] == "m2a_trimmed_123"

        # record_usage_event survives NaN/Inf/bad latency and caps by_key/by_account at 500
        st.record_usage_event("chat", "muse-spark", "k1", "a1", True, latency_ms=float("nan"))
        st.record_usage_event("chat", "muse-spark", "k1", "a1", True, latency_ms=float("inf"))
        st.record_usage_event("chat", "muse-spark", "k1", "a1", False, latency_ms="bad")
        for i in range(520):
            st.record_usage_event("chat", "muse-spark", f"key_{i}", f"acc_{i}", True, latency_ms=10)
        an = st.get_analytics(days=True)
        assert an["days"] == 7
        daily_rec = next(iter(st.analytics["daily"].values()))
        assert len(daily_rec["by_key"]) <= 501  # 500 + "other"
        assert len(daily_rec["by_account"]) <= 501
        assert st.get_daily_for_key("key_0", days="bad")

        # Node weight handles bool / bad string / huge int safely
        nd = st.add_node("n1", "https://peer.example.com", "m2a_peer", weight=True)
        assert nd["weight"] == 1
        nd2 = st.update_node(nd["id"], weight=999)
        assert nd2 is not None and nd2["weight"] == 100
        nd3 = st.update_node(nd["id"], weight="oops")
        assert nd3 is not None and nd3["weight"] == 1
        st.nodes[0]["weight"] = "corrupt"
        assert st.public_node(st.nodes[0])["weight"] == 1
    print("PASS: store.py backup validation, key trimming, analytics NaN/cap & node weight safety")


def test_task_timing_error_truncation():
    captured = {}

    class _FakeStore:
        def update_task_if_active(self, tid, **kw):
            captured.update(kw)
            return kw

    tt = TaskTiming(_FakeStore(), "t1")
    tt.error("E" * 2000)
    assert len(captured["last_error"]) == 500
    print("PASS: generation_timing.py TaskTiming.error truncates to 500 chars")


if __name__ == "__main__":
    test_config_export_dotenv_and_login_import_bounds()
    test_store_backup_analytics_and_node_weight_hardening()
    test_task_timing_error_truncation()
    print("ALL v1.21.1 ROUND 2 TESTS PASSED")
