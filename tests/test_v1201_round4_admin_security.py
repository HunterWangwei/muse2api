"""Round 4 (v1.20.1) admin, security, S3, webhook, advisor, metrics, storage & updater tests."""
from __future__ import annotations

import asyncio
import io
import os
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("MUSE2API_KEY", "r4-master-key")

import app as app_mod  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from store import Store  # noqa: E402


def _make_store(tmp: str) -> Store:
    data = Path(tmp) / "data"
    (data / "media").mkdir(parents=True, exist_ok=True)
    (data / "downloads").mkdir(parents=True, exist_ok=True)
    (data / "thumbnails").mkdir(parents=True, exist_ok=True)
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


def _expect_http(fn, status: int) -> HTTPException:
    try:
        fn()
    except HTTPException as exc:
        assert exc.status_code == status, f"expected {status}, got {exc.status_code}: {exc.detail}"
        return exc
    raise AssertionError(f"expected HTTPException({status})")


def test_apikey_viewer_collision_and_nonascii():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        with patch.object(app_mod, "store", st), \
             patch.object(app_mod.CFG, "api_key", "r4-master-key"), \
             patch.object(app_mod.CFG, "viewer_key", "viewer_secret_99"):
            _expect_http(lambda: app_mod.create_apikey({"name": "bad", "key": "viewer_secret_99"}), 409)
            created = app_mod.create_apikey({"name": "ok1", "key": "m2a_custom_ok_123"})
            kid = created["api_key"]["id"]
            _expect_http(lambda: app_mod.patch_apikey(kid, {"key": "viewer_secret_99"}), 409)
            # Non-ASCII key comparison must not raise TypeError
            assert app_mod._const_eq("中文密钥", "ascii-key") is False
            # Export zeros stale daily/monthly counters
            old_day = "2020-01-01"
            old_ym = "2020-01"
            st.api_keys[0]["daily_date"] = old_day
            st.api_keys[0]["daily_count"] = 42
            st.api_keys[0]["monthly_ym"] = old_ym
            st.api_keys[0]["monthly_count"] = 99
            exported = app_mod.export_apikeys_report(format="json")
            row = exported["api_keys"][0]
            assert row["daily_count"] == 0 and row["monthly_count"] == 0
    print("PASS: apikey viewer collision 409, non-ASCII _const_eq & stale export counters zeroed")


def test_s3_and_webhook_validation_and_sync():
    # S3 public_url_base ctrl/ws/userinfo rejected
    for bad in ("https://cdn.example.com\n", "https://u:p@cdn.example.com", "https://cdn.example.com/a b"):
        _expect_http(lambda b=bad: app_mod._s3_validate_fields({"public_url_base": b}), 400)
    # S3 endpoint query, fragment, port 0, trailing-dot metadata host, empty DNS
    for bad_ep in (
        "https://s3.example.com?foo=bar",
        "https://s3.example.com#frag",
        "https://s3.example.com:0",
        "http://metadata.google.internal./",
    ):
        _expect_http(lambda u=bad_ep: app_mod._s3_validate_endpoint(u), 400)
    with patch("socket.getaddrinfo", return_value=[]):
        _expect_http(lambda: app_mod._s3_validate_endpoint("https://empty-dns.example.com", fail_on_dns=True), 400)

    # S3 SigV4 strips leading / on object_key & normalizes endpoint path
    captured = {}

    def fake_put(url, **kwargs):
        captured["url"] = url
        resp = SimpleNamespace(status_code=200, close=lambda: captured.setdefault("closed", True))
        return resp

    with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
         patch("requests.put", side_effect=fake_put):
        out_url = app_mod._s3_sigv4_put(
            {"bucket": "myb", "region": "auto", "access_key": "ak", "secret_key": "sk",
             "endpoint_url": "https://s3.example.com/a%20b"},
            "/folder/file.png", b"data", "image/png",
        )
    assert "//folder/" not in out_url and "/myb/folder/file.png" in captured["url"]
    assert captured.get("closed") is True

    # _maybe_sync_media_to_s3 preserves prefix="" and clears thumbnail on delete_local
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        st.save_s3({"enabled": True, "bucket": "myb", "prefix": "", "access_key": "ak",
                    "secret_key": "sk", "delete_local": True})
        fp = Path(tmp) / "data" / "media" / "pic.png"
        fp.write_bytes(b"pngdata")
        seen_keys = []
        with patch.object(app_mod, "store", st), \
             patch.object(app_mod, "_s3_sigv4_put", side_effect=lambda cfg, k, d, ct: seen_keys.append(k) or f"https://cdn/{k}"), \
             patch.object(app_mod, "_clear_media_thumbnail") as mock_clr:
            res = app_mod._maybe_sync_media_to_s3("pic.png", str(fp))
        assert res == "https://cdn/pic.png" and seen_keys == ["pic.png"]
        assert not fp.exists() and mock_clr.called

        # test_s3_config sanitizes unexpected exception message
        with patch.object(app_mod, "store", st), \
             patch.object(app_mod, "_s3_sigv4_put", side_effect=RuntimeError("super-secret-detail")):
            exc = _expect_http(lambda: asyncio.run(app_mod.test_s3_config()), 502)
            assert "super-secret-detail" not in str(exc.detail) and "RuntimeError" in str(exc.detail)

        # sync_all_media_to_s3 checks missing access_key/secret_key upfront
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp2:
            st_nokey = _make_store(tmp2)
            st_nokey.save_s3({"enabled": True, "bucket": "myb"})
            with patch.object(app_mod, "store", st_nokey):
                _expect_http(lambda: asyncio.run(app_mod.sync_all_media_to_s3({})), 400)

    # Webhook URL ctrl before strip, port 0, empty DNS
    with patch.object(app_mod.CFG, "webhook_allow_private", False):
        _expect_http(lambda: app_mod._validate_webhook_url("https://hooks.example.com/ok\n"), 400)
        _expect_http(lambda: app_mod._validate_webhook_url("https://hooks.example.com:0/ok"), 400)
        with patch("socket.getaddrinfo", return_value=[]):
            _expect_http(lambda: app_mod._validate_webhook_url("https://empty.example.com/ok"), 400)
    print("PASS: S3/webhook validation, prefix='', thumbnail clear & error sanitization")


def test_advisor_autofix_disable_error_and_metrics():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        now = int(time.time())
        a_healthy = st.add_account({"hatch_sess": "h"}, label="healthy")
        a_circ = st.add_account({"hatch_sess": "c"}, label="circ")
        a_circ["circuit_open_until"] = now + 300
        a_exp_circ = st.add_account({"hatch_sess": "ec"}, label="exp_circ",
                                    cookies_exp={"hatch_vml": now - 600})
        a_exp_circ["circuit_open_until"] = now + 300
        a_nocookie = st.add_account({}, label="empty")
        a_err_busy = st.add_account({"hatch_sess": "eb"}, label="err_busy")
        a_err_busy["ok"] = False
        a_err_free = st.add_account({"hatch_sess": "ef"}, label="err_free")
        a_err_free["ok"] = False

        with patch.object(app_mod, "store", st):
            adv = app_mod.get_pool_advisor()
            # Only a_healthy, a_err_busy? Wait: a_healthy has ok=None, cookie_count=1, not expired, no circuit.
            assert adv["summary"]["healthy_accounts"] == 1
            _expect_http(lambda: app_mod.pool_advisor_autofix("bad"), 400)
            _expect_http(lambda: app_mod.pool_advisor_autofix({"dry_run": "yes"}), 400)

            with app_mod.ACCOUNT_POOL.cond:
                app_mod.ACCOUNT_POOL.busy_accounts.add(a_err_busy["id"])
            try:
                fix = app_mod.pool_advisor_autofix({"dry_run": False, "actions": ["disable_expired", "clear_circuits"]})
                # a_exp_circ disabled in step 1 must NOT be counted again in clear_circuits
                assert fix["actions"]["disable_expired"]["count"] == 1
                assert fix["actions"]["clear_circuits"]["count"] == 1
                assert fix["total_affected"] == 2

                # disable_error_accounts skips busy account and reports skipped_busy only when > 0
                dis = app_mod.disable_error_accounts()
                assert dis == {"ok": True, "disabled": 1, "skipped_busy": 1}
                assert st.get_account(a_err_busy["id"])["enabled"] is True
                assert st.get_account(a_err_free["id"])["enabled"] is False
            finally:
                with app_mod.ACCOUNT_POOL.cond:
                    app_mod.ACCOUNT_POOL.busy_accounts.discard(a_err_busy["id"])

            # /metrics enforces IP access even when metrics_public=True and merges colliding reasons
            st.analytics["daily"][time.strftime("%Y-%m-%d", time.localtime(now))] = {
                "calls": 3, "ok": 0, "fail": 3,
                "fail_by_reason": {"foo-bar": 1, "foo/bar": 2},
            }
            with patch.object(app_mod.CFG, "metrics_public", True), \
                 patch.object(app_mod, "_enforce_ip_access", side_effect=HTTPException(403, "ip denied")):
                _expect_http(lambda: app_mod.prometheus_metrics(), 403)
            with patch.object(app_mod.CFG, "metrics_public", True), \
                 patch.object(app_mod, "_enforce_ip_access"):
                resp = app_mod.prometheus_metrics()
                txt = resp.body.decode("utf-8")
                assert txt.count('reason="foo_bar"') == 1
                assert 'muse2api_failures_by_reason_total{reason="foo_bar"} 3' in txt
    print("PASS: advisor healthy filter, autofix guards, disable_error busy skip & /metrics hardening")


def test_webhook_replay_callback_digest_proxy_nodes_and_backup():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        with patch.object(app_mod, "store", st), \
             patch.object(app_mod.CFG, "webhook_allow_private", True):
            with app_mod._WEBHOOK_DELIVERIES_LOCK:
                app_mod._WEBHOOK_DELIVERIES.clear()
            app_mod._record_webhook_delivery(
                "task_callback", "callback", "cb.example.com", 502, False, 10, "HTTP 502",
                payload_data={"task_id": "t1"}, callback_url="https://cb.example.com/hook",
            )
            app_mod._record_webhook_delivery(
                "task_callback", "callback", "cb.example.com", 502, False, 10, "HTTP 502",
                payload_data={"task_id": "t2"}, callback_url=None,
            )
            with app_mod._WEBHOOK_DELIVERIES_LOCK:
                did_ok = app_mod._WEBHOOK_DELIVERIES[0]["id"]
                did_no = app_mod._WEBHOOK_DELIVERIES[1]["id"]
            _expect_http(lambda: asyncio.run(app_mod.replay_webhook_delivery(did_no)), 400)
            with patch.object(app_mod, "_send_task_callback_sync", return_value=True) as mock_cb:
                r = asyncio.run(app_mod.replay_webhook_delivery(did_ok))
                assert r["ok"] is True and r["format"] == "callback"
                assert mock_cb.call_args.args[0] == "https://cb.example.com/hook"
            with patch.object(app_mod, "_send_task_callback_sync", return_value=False):
                _expect_http(lambda: asyncio.run(app_mod.replay_webhook_delivery(did_ok)), 502)

            # _send_webhook_sync closes response
            closed = {"n": 0}
            fake_resp = SimpleNamespace(status_code=200, close=lambda: closed.__setitem__("n", closed["n"] + 1))
            with patch("requests.post", return_value=fake_resp):
                app_mod._send_webhook_sync({"url": "https://wh.example.com/x", "format": "generic"}, "webhook_test", {})
            assert closed["n"] == 1

            # send_digest_now sends even when webhook enabled=False
            st.save_webhook({"enabled": False, "url": "https://wh.example.com/digest", "format": "generic"})
            with patch.object(app_mod, "_send_webhook_sync", return_value={"ok": True, "status_code": 200}) as mock_wh:
                d_res = asyncio.run(app_mod.send_digest_now())
                assert d_res["ok"] is True and mock_wh.called

            # create_proxy_entry batch pre-validates all lines
            _expect_http(lambda: app_mod.create_proxy_entry({"batch": "p1|http://1.2.3.4:8080\np2|not-a-proxy"}), 400)
            assert st.list_proxies() == []

            # assign_proxy_pool rejects non-list proxy_ids
            _expect_http(lambda: app_mod.assign_proxy_pool({"mode": "round_robin", "proxy_ids": "bad"}), 400)

            # Federation node api_key validation & _test_node_sync closes response
            for bad_ak in ("has space", "ctrl\nkey", "非ascii"):
                _expect_http(lambda ak=bad_ak: app_mod.create_federation_node({
                    "base_url": "https://node.example.com/v1", "api_key": ak,
                }), 400)
            nd = app_mod.create_federation_node({"base_url": "https://node.example.com/v1", "api_key": "m2a_node_ok"})["node"]
            _expect_http(lambda: app_mod.patch_federation_node(nd["id"], {"api_key": "bad key"}), 400)
            n_closed = {"n": 0}
            fake_get = SimpleNamespace(status_code=200, json=lambda: {"data": []},
                                       close=lambda: n_closed.__setitem__("n", n_closed["n"] + 1))
            with patch.object(app_mod, "_s3_validate_endpoint", return_value="https://node.example.com/v1"), \
                 patch("requests.get", return_value=fake_get):
                app_mod._test_node_sync(nd["id"])
            assert n_closed["n"] == 1

            # import_config_backup persists normalized fields & blocks replace when busy
            bundle = {
                "proxies": [{"id": "px1", "name": "p1", "proxy": {"server": "http://u:p@1.2.3.4:8080"}}],
                "api_keys": [{"id": "k1", "name": "key1", "key": "m2a_bak_12345678",
                              "allowed_ips": ["10.0.0.1"], "allowed_endpoints": ["CHAT"]}],
            }
            app_mod.import_config_backup({"backup": bundle, "mode": "merge"})
            assert st.get_proxy("px1")["proxy"]["username"] == "u"
            assert st.get_api_key("k1")["allowed_endpoints"] == ["chat"]
            with app_mod.ACCOUNT_POOL.cond:
                app_mod.ACCOUNT_POOL.busy_accounts.add("busy-1")
            try:
                _expect_http(lambda: app_mod.import_config_backup({"accounts": [], "mode": "replace"}), 409)
            finally:
                with app_mod.ACCOUNT_POOL.cond:
                    app_mod.ACCOUNT_POOL.busy_accounts.discard("busy-1")
    print("PASS: callback replay, response close, force digest, proxy/node/backup hardening")


def test_storage_media_and_updater():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)
        media_dir = Path(tmp) / "data" / "media"
        cfg_patch = SimpleNamespace(
            base_dir=tmp,
            data_dir=str(Path(tmp) / "data"),
            media_dir=str(media_dir),
            download_dir=str(Path(tmp) / "data" / "downloads"),
            download_temp_ttl=10,
            media_retention_days=1,
            api_key="r4-master-key",
            viewer_key="",
        )
        with patch.object(app_mod, "store", st), patch.object(app_mod, "CFG", cfg_patch):
            # download_media_zip returns 404 for missing file
            _expect_http(lambda: app_mod.download_media_zip({"names": ["missing.png"]}), 404)

            # delete_single_media & delete_media sanitize OSError to type name
            f1 = media_dir / "locked.png"
            f1.write_bytes(b"abc")
            with patch("os.remove", side_effect=PermissionError("secret OS path")):
                exc = _expect_http(lambda: app_mod.delete_single_media("locked.png"), 500)
                assert "PermissionError" in str(exc.detail) and "secret OS path" not in str(exc.detail)
                dres = app_mod.delete_media({"names": ["locked.png"]})
                assert "PermissionError" in dres["errors"][0] and "secret OS path" not in dres["errors"][0]

            # media_duplicates_clean aborts group if keeper changed/vanished
            k_file = media_dir / "a_keep.png"
            d_file = media_dir / "b_dup.png"
            k_file.write_bytes(b"same-bytes")
            d_file.write_bytes(b"same-bytes")
            now = int(time.time())
            fake_scan = {"groups": [{"full_sha256": "deadbeef", "files": [
                {"name": "a_keep.png", "size": 10, "mtime": now, "favorite": False},
                {"name": "b_dup.png", "size": 10, "mtime": now - 5, "favorite": False},
            ]}]}
            with patch.object(app_mod, "_scan_media_duplicates", return_value=fake_scan):
                cres = app_mod.media_duplicates_clean({"keep": "newest"})
            assert cres["removed"] == 0 and d_file.exists()

            # _cleanup_storage_sync protects newly favorited file & re-scans before pruning orphan meta
            old_file = media_dir / "old.png"
            old_file.write_bytes(b"old")
            old_ts = time.time() - 5 * 86400
            os.utime(old_file, (old_ts, old_ts))
            new_file = media_dir / "fresh.png"
            st.set_media_info("fresh.png", tags=["keep"])
            orig_remove = os.remove

            orig_is_fav = st.is_media_favorite

            def fav_during_scan(name):
                if name == "old.png":
                    if not orig_is_fav("old.png"):
                        st.set_media_favorite("old.png", True)
                    return True
                return orig_is_fav(name)

            with patch.object(st, "is_media_favorite", side_effect=fav_during_scan):
                new_file.write_bytes(b"new-content")
                app_mod._cleanup_storage_sync(include_media=True)
            assert old_file.exists()
            assert st.get_media_meta("fresh.png").get("tags") == ["keep"]

        # SemVer _version_key ordering
        assert app_mod._version_key("1.20.0") > app_mod._version_key("1.20.0-beta.1")
        assert app_mod._version_key("1.20") == app_mod._version_key("1.20.0")
        assert app_mod._version_key("1.20.0-beta.2") < app_mod._version_key("1.20.0-rc.1")
        assert app_mod._version_key("1.20.0-2") < app_mod._version_key("1.20.0-alpha")

        # _github_update_get closes non-2xx mirror response and chains relay.close() for SOCKS5 stream
        mirror_closed = {"n": 0}
        def fake_gh_get(url, **kw):
            if url.startswith("https://mirror.example/"):
                return SimpleNamespace(status_code=502, close=lambda: mirror_closed.__setitem__("n", mirror_closed["n"] + 1))
            return SimpleNamespace(status_code=200, close=lambda: None)

        env_map = {"MUSE2API_GITHUB_PROXY_PREFIX": "https://mirror.example", "MUSE2API_GITHUB_UPDATE_PROXY": ""}
        with patch.object(app_mod, "_read_env_key", side_effect=lambda k: env_map.get(k, "")), \
             patch("requests.get", side_effect=fake_gh_get):
            app_mod._github_update_get("https://api.github.com/test")
        assert mirror_closed["n"] == 1

        relay_closed = {"n": 0}
        resp_closed = {"n": 0}
        fake_relay = SimpleNamespace(url="http://127.0.0.1:9999", close=lambda: relay_closed.__setitem__("n", relay_closed["n"] + 1))
        fake_stream_resp = SimpleNamespace(status_code=200, close=lambda: resp_closed.__setitem__("n", resp_closed["n"] + 1))
        env_socks = {"MUSE2API_GITHUB_UPDATE_PROXY": "socks5://127.0.0.1:1080"}
        with patch.object(app_mod, "_read_env_key", side_effect=lambda k: env_socks.get(k, "")), \
             patch("proxy.HTTPProxyRelay", return_value=fake_relay), \
             patch("requests.get", return_value=fake_stream_resp):
            sr = app_mod._github_update_get("https://api.github.com/tar", stream=True)
            sr.close()
        assert resp_closed["n"] == 1 and relay_closed["n"] == 1

        # _upgrade_from_github_sync_locked rejects \x00 in member path & catches fallback fetch errors as 502
        bad_buf = io.BytesIO()
        with tarfile.open(fileobj=bad_buf, mode="w:gz") as tf:
            ti = tarfile.TarInfo("repo/placeholder.py")
            ti.size = 3
            tf.addfile(ti, io.BytesIO(b"abc"))
        nul_member = tarfile.TarInfo("repo/evil\x00name.py")
        nul_member.size = 3
        sha = "a" * 40
        with patch.object(app_mod, "BASE_DIR", tmp), \
             patch.object(app_mod, "MANAGED_DEPLOYMENT", False), \
             patch.object(app_mod, "store", st), \
             patch.object(tarfile.TarFile, "getmembers", return_value=[nul_member]), \
             patch.object(app_mod, "_check_update_sync", return_value={"remote_commit": sha, "local_version": "1.20.0", "remote_version": "1.20.1"}), \
             patch.object(app_mod, "_ensure_git_repo", side_effect=RuntimeError("no git")), \
             patch.object(app_mod, "_github_update_get", return_value=SimpleNamespace(status_code=200, content=bad_buf.getvalue(), close=lambda: None)):
            _expect_http(app_mod._upgrade_from_github_sync_locked, 502)
            assert not any(p.name.startswith(".upgrade-stage-") for p in Path(tmp).iterdir())

        with patch.object(app_mod, "BASE_DIR", tmp), \
             patch.object(app_mod, "MANAGED_DEPLOYMENT", False), \
             patch.object(app_mod, "store", st), \
             patch.object(app_mod, "_check_update_sync", return_value={"remote_commit": sha, "local_version": "1.20.0", "remote_version": "1.20.1"}), \
             patch.object(app_mod, "_ensure_git_repo", side_effect=RuntimeError("no git")), \
             patch.object(app_mod, "_github_update_get", side_effect=RuntimeError("network down")):
            _expect_http(app_mod._upgrade_from_github_sync_locked, 502)

        # admin_repo_push rejects \x00 in msg and redacts raw token in git error
        _expect_http(lambda: asyncio.run(app_mod.admin_repo_push({"message": "bad\x00msg"})), 400)
        raw_tok = "tok_secret_value_xyz"
        fake_fail = SimpleNamespace(returncode=1, stdout="", stderr=f"fatal: leaked {raw_tok} here")
        with patch.object(app_mod, "_read_env_key", return_value=raw_tok), \
             patch.object(app_mod, "_ensure_git_repo"), \
             patch.object(app_mod, "_git", return_value=fake_fail):
            exc = _expect_http(lambda: asyncio.run(app_mod.admin_repo_push({"message": "sync"})), 500)
            assert raw_tok not in str(exc.detail) and "***" in str(exc.detail)
    print("PASS: storage/media guards, SemVer _version_key, SOCKS5 stream relay, staged upgrade & push redaction")


if __name__ == "__main__":
    test_apikey_viewer_collision_and_nonascii()
    test_s3_and_webhook_validation_and_sync()
    test_advisor_autofix_disable_error_and_metrics()
    test_webhook_replay_callback_digest_proxy_nodes_and_backup()
    test_storage_media_and_updater()
    print("ALL v1.20.1 ROUND 4 ADMIN & SECURITY TESTS PASSED")
