"""Round 2 (v1.21.3) regression tests: store.py bool/invalid numeric hardening."""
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


def test_store_round2_hardening():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        st = _make_store(tmp)

        # Account priority bool/bad/clamping
        a1 = st.add_account({"hatch_sess": "s1"}, label="p1", priority=True)
        assert a1["priority"] == 0, a1["priority"]
        a2 = st.add_account({"hatch_sess": "s2"}, label="p2", priority=999)
        assert a2["priority"] == 100
        a1_u = st.update_account(a1["id"], priority=5)
        assert a1_u is not None and a1_u["priority"] == 5
        a1_bad = st.update_account(a1["id"], priority=True)
        assert a1_bad is not None and a1_bad["priority"] == 5
        a1_bad2 = st.update_account(a1["id"], priority="oops")
        assert a1_bad2 is not None and a1_bad2["priority"] == 5

        # record_account_outcome() latency_ms NaN/Inf safe
        m1 = st.record_account_outcome(a1["id"], True, latency_ms=float("nan"), reason="ok")
        assert m1 is not None and m1["health_events"][-1]["latency_ms"] == 0
        m2 = st.record_account_outcome(a1["id"], True, latency_ms=float("inf"), reason="ok")
        assert m2 is not None and m2["health_events"][-1]["latency_ms"] == 0

        # add_api_key bool/bad limits and expires_at
        k = st.add_api_key(
            "k1", "m2a_k1_secret",
            rpm_limit=True, daily_limit="bad", monthly_limit=False,
            total_limit=float("nan"), max_concurrency=True, credit_limit="oops",
            expires_at=True,
        )
        assert (k["rpm_limit"], k["daily_limit"], k["monthly_limit"],
                k["total_limit"], k["max_concurrency"], k["credit_limit"],
                k["expires_at"]) == (0, 0, 0, 0, 0, 0, None), k

        # add_template / update_template duration bool/Inf/bad/clamp
        t1 = st.add_template("tpl1", "video", "cat", duration=True)
        assert t1["duration"] is None
        t2 = st.add_template("tpl2", "video", "dog", duration=float("inf"))
        assert t2["duration"] is None
        t3 = st.add_template("tpl3", "video", "bird", duration=12)
        assert t3["duration"] == 12
        t3_u1 = st.update_template(t3["id"], duration="bad")
        assert t3_u1 is not None and t3_u1["duration"] is None
        t3_u2 = st.update_template(t3["id"], duration=99)
        assert t3_u2 is not None and t3_u2["duration"] == 30
        t3_u3 = st.update_template(t3["id"], duration=True)
        assert t3_u3 is not None and t3_u3["duration"] is None
    print("PASS: store.py account priority, mark latency, add_api_key & template duration hardening")


if __name__ == "__main__":
    test_store_round2_hardening()
    print("ALL v1.21.3 ROUND 2 TESTS PASSED")
