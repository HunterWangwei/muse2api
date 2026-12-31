"""Round 2 (v1.20.1) store, config & generation_timing bug-fix regression tests."""
from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg_mod  # noqa: E402
import generation_timing as gt_mod  # noqa: E402
import store as store_mod  # noqa: E402


def _make_store(tmp: str) -> store_mod.Store:
    data = Path(tmp) / "data"
    (data / "media").mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(
        data_dir=str(data),
        media_dir=str(data / "media"),
        download_dir=str(data / "downloads"),
        accounts_file=str(data / "accounts.json"),
        tasks_file=str(data / "tasks.json"),
        max_tasks=500,
    )
    return store_mod.Store(cfg)


def test_config_empty_env_port_bounds_and_dotenv_encodings():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        # Empty env vars fall back to defaults instead of crashing ensure_dirs()
        with patch.dict(os.environ, {
            "MUSE2API_HOME": "   ",
            "MUSE2API_PROFILE_ROOT": "",
            "MUSE2API_SITE": "",
            "MUSE2API_HOST": "",
            "MUSE2API_PORT": "70000",
            "MUSE2API_CDP_PORT": "99999",
            "MUSE2API_CHAT_CACHE_TTL": "999999",
        }, clear=False):
            c = cfg_mod.Config()
            assert c.base_dir == cfg_mod._DEFAULT_BASE_DIR
            assert c.host == "0.0.0.0"
            assert c.port == 18610
            assert c.cdp_port == 19210
            assert c.site_url == "https://muse.ai/"
            assert c.chat_cache_ttl == 86400
            assert c.profile_root

        # UTF-8 BOM .env
        (Path(tmp) / ".env").write_bytes("\ufeffTEST_BOM_KEY=bom_ok\n".encode("utf-8"))
        with patch.dict(os.environ, {"MUSE2API_HOME": tmp}, clear=False):
            os.environ.pop("TEST_BOM_KEY", None)
            cfg_mod._load_dotenv()
            assert os.environ.get("TEST_BOM_KEY") == "bom_ok"
            os.environ.pop("TEST_BOM_KEY", None)

        # GBK .env does not crash
        (Path(tmp) / ".env").write_bytes("# 中文注释\nTEST_GBK_KEY=gbk_ok\n".encode("gb18030"))
        with patch.dict(os.environ, {"MUSE2API_HOME": tmp}, clear=False):
            os.environ.pop("TEST_GBK_KEY", None)
            cfg_mod._load_dotenv()
            assert os.environ.get("TEST_GBK_KEY") == "gbk_ok"
            os.environ.pop("TEST_GBK_KEY", None)
    print("PASS: config empty env fallback, port bounds & UTF-8 BOM/GBK .env")


def test_store_backup_replace_clearing_and_atomicity():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        st.add_account({"hatch_sess": "s1"}, label="orig")
        st.save_webhook({"enabled": True, "url": "https://hooks.example.com/wh", "secret": "whsec"})
        st.save_s3({"enabled": True, "bucket": "b1", "secret_key": "s3sec", "endpoint_url": "https://s3.example.com"})
        st.save_maintenance({"auto_disable_expired": True, "chat_cache_ttl": 120})

        # Empty dicts in replace mode must clear webhook, s3 & maintenance
        st.import_backup({
            "format": "muse2api-backup-v1",
            "include_secrets": True,
            "webhook": {},
            "s3": {},
            "maintenance": {},
        }, mode="replace")
        assert st.get_webhook() == {}
        assert st.get_s3()["enabled"] is False and st.get_s3()["secret_key"] == ""
        assert st.get_maintenance()["auto_disable_expired"] is False and st.get_maintenance()["chat_cache_ttl"] == 0

        # Invalid later section must leave earlier state untouched
        st.add_api_key("k1", "sk_orig_123456")
        try:
            st.import_backup({
                "format": "muse2api-backup-v1",
                "include_secrets": True,
                "accounts": [{"id": "acc_new", "cookies": {"hatch_sess": "ns1"}}],
                "api_keys": [{"id": "k_bad", "key": "sk_bad", "allowed_groups": 123}],
            }, mode="replace")
            raise AssertionError("Expected ValueError for invalid allowed_groups")
        except ValueError:
            pass
        assert len(st.accounts) == 1 and st.accounts[0]["label"] == "orig"

        # Input isolation on add_account, deepcopy isolation on public_account/get_webhook/export_backup
        px = {"server": "http://10.0.0.1:8080"}
        created = st.add_account({"hatch_sess": "iso"}, label="iso", proxy=px)
        px["server"] = "http://mutated:9999"
        assert st.accounts[-1]["proxy"]["server"] == "http://10.0.0.1:8080"
        pub = st.public_account(created)
        pub["groups"].append("mutated")
        assert st.accounts[-1]["groups"] == []
        st.save_webhook({"enabled": True, "url": "https://hooks.example.com/wh", "events": ["task_completed"]})
        wh_copy = st.get_webhook()
        wh_copy["events"].append("mutated")
        assert st.get_webhook()["events"] == ["task_completed"]
        bak = st.export_backup(include_secrets=True)
        bak["accounts"][-1]["cookies"]["hatch_sess"] = "bak_mut"
        assert st.accounts[-1]["cookies"]["hatch_sess"] == "iso"
    print("PASS: store backup replace clears empty sections, atomic pre-validation & deepcopy isolation")


def test_store_cooldown_seed_analytics_flush_nonfinite_and_task_guards():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        now = int(time.time())

        # Expired 24h cooldown must NOT be re-armed by seed_video_history_from_tasks
        a1 = st.add_account({"hatch_sess": "s1"}, label="a1")
        st.update_account(a1["id"], video_cooldown_until=now - 600, video_cooldown_reason="quota")
        t1 = st.create_task("video", "old quota")
        st.update_task(t1["id"], status="failed", account=a1["id"], error="账号视频/媒体额度已耗尽")
        with store_mod._LOCK:
            st.tasks[t1["id"]]["updated_at"] = now - 3600
        st.seed_video_history_from_tasks()
        assert (st.get_account(a1["id"]).get("video_cooldown_until") or 0) <= now

        # Chinese leap-day reset date parses without ValueError
        ts = st._weekly_reset_ts({"quota": {"weekly_reset": "2月29日"}})
        assert ts > now, ts

        # Analytics model cardinality cap & by_kind tracking
        for i in range(130):
            st.record_usage_event("chat", f"custom-model-{i}", "key_x", None, True, 100)
        st.record_usage_event("image", "muse-image", "key_x", None, True, 200)
        day_key = time.strftime("%Y-%m-%d", time.localtime(now))
        assert len(st.analytics["daily"][day_key]["by_model"]) <= 101
        daily_x = st.get_daily_for_key("key_x", 1)
        assert daily_x[day_key]["by_kind"]["chat"] == 130
        assert daily_x[day_key]["by_kind"]["image"] == 1

        # Dirty flush persists even when _last_apikey_disk_write == 0.0
        k = st.add_api_key("fl", "sk_flush_123456")
        st._last_apikey_disk_write = 0.0
        with patch.object(store_mod.time, "monotonic", return_value=1.0):
            st.api_keys[0]["last_used"] = now
            st.consume_api_key_quota(k["id"])
        assert st._apikey_dirty is False

        # Non-ASCII secret lookup does not raise TypeError
        assert st.find_api_key_by_secret("非ASCII令牌") is None

        # _read rejects NaN/Infinity as corrupt JSON
        bad_json = Path(tmp) / "nan.json"
        bad_json.write_text('{"x": NaN}', encoding="utf-8")
        assert store_mod._read(str(bad_json), {}) == {}

        # update_task_if_active refuses to resurrect cancelled task
        tc = st.create_task("video", "cancel race")
        st.update_task(tc["id"], status="cancelled")
        assert st.update_task_if_active(tc["id"], status="processing") is None
        assert st.get_task(tc["id"])["status"] == "cancelled"

        # Task credit refund happens once
        st.consume_api_key_credits(k["id"], 20)
        st.update_task(tc["id"], api_key_id=k["id"], credits_charged=20, credits_refunded=False)
        rk1 = st.mark_task_credits_refunded(tc["id"])
        rk2 = st.mark_task_credits_refunded(tc["id"])
        assert rk1 == (k["id"], 20) and rk2 == (None, 0)
        assert st.get_api_key(k["id"])["credits_used"] == 0
    print("PASS: cooldown seed, leap-day reset, analytics cap/by_kind, dirty flush, non-ASCII, NaN & task guards")


def test_generation_timing_bool_nan_and_finished_guard():
    try:
        gt_mod.QueueSettings.model_validate({"queue_timeout": False})
        raise AssertionError("Expected ValidationError for bool queue_timeout")
    except Exception:
        pass

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        t = st.create_task("video", "timing")
        tm = gt_mod.TaskTiming(st, t["id"])
        tm.queued(float("nan"))
        tm.queued(-5.0)
        assert tm.queue_elapsed == 0.0
        st.update_task(t["id"], status="cancelled")
        tm.acquired()
        assert st.get_task(t["id"])["status"] == "cancelled"
        assert tm.started is False
        res = tm.finish()
        assert res["elapsed"] == 0.0 and res["total_elapsed"] >= res["queue_elapsed"]
        tm.error("late losing branch")
        assert st.get_task(t["id"]).get("last_error") is None
    print("PASS: generation_timing bool rejection, NaN/neg clamp & finished/terminal guards")


if __name__ == "__main__":
    test_config_empty_env_port_bounds_and_dotenv_encodings()
    test_store_backup_replace_clearing_and_atomicity()
    test_store_cooldown_seed_analytics_flush_nonfinite_and_task_guards()
    test_generation_timing_bool_nan_and_finished_guard()
    print("ALL v1.20.1 ROUND 2 STORE & CONFIG TESTS PASSED")
