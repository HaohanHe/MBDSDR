# SPDX-License-Identifier: MIT
"""录音库保留策略（P9-4）：规则可解释、dry-run 可预演、执行需确认、不静默删。"""
import os
import shutil
import sys
from datetime import datetime, timezone

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mbdsdr_ai.recorder import IQRecorder  # noqa: E402
from mbdsdr_ai.recording_library import (  # noqa: E402
    RecordingLibrary, RetentionPolicy,
)

NOW = datetime(2026, 11, 4, 12, 0, 0, tzinfo=timezone.utc)


def make_recording(root, name, *, n=8):
    rec = IQRecorder(str(root / name), sample_rate=1.0e6,
                     center_freq_hz=100.0e6, device="RTL-SDR")
    assert rec.open()
    rec.write(np.ones(n, dtype=np.complex64))
    assert rec.close()
    return str(root / (name + ".sigmf-data"))


def set_start_time(lib, entry_id, iso):
    res = lib.update_entry(entry_id, start_time=iso)
    assert res.ok
    return res


def test_capacity_dry_run_reports_candidates_without_changes(tmp_path):
    lib = RecordingLibrary(str(tmp_path))
    ids = []
    for i, days in enumerate((3.0, 2.0, 1.0)):
        data = make_recording(tmp_path, f"r{i}")
        entry_id = lib.add_recording(data).data["entry_id"]
        ids.append(entry_id)
        set_start_time(lib, entry_id,
                       (NOW.replace(hour=12) - _days(days)).isoformat())
    before = open(lib.library_path, "r", encoding="utf-8").read()

    policy = RetentionPolicy(max_total_bytes=100)   # 每条 64 字节，共 192
    plan = lib.plan_retention(policy, now=NOW)
    assert plan.ok and plan.code == "dry_run"
    data = plan.data
    assert data["active_bytes"] == 192
    assert data["would_free_bytes"] == 128          # 移出最旧两条
    assert [c["entry_id"] for c in data["candidates"]] == ids[:2]
    assert data["candidates"][0]["age_basis"] == "start_time"
    assert any("容量" in r for r in data["candidates"][0]["reasons"])
    assert data["kept_entries"] == 1
    # dry-run 不改索引、不动文件
    assert open(lib.library_path, "r", encoding="utf-8").read() == before
    for i in range(3):
        assert os.path.exists(str(tmp_path / f"r{i}.sigmf-data"))


def test_apply_requires_explicit_confirmation(tmp_path):
    data = make_recording(tmp_path, "c1")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    set_start_time(lib, entry_id, "2026-01-01T00:00:00+00:00")
    policy = RetentionPolicy(max_age_days=30)
    res = lib.apply_retention(policy, now=NOW)
    assert not res.ok and res.code == "confirmation_required"
    assert res.data["plan"]["candidates"]
    assert os.path.exists(data)
    entry = lib.load().data["entries"][0]
    assert entry["state"] == "ok"


def test_retention_meta_failure_rolls_back_only_that_entry(
        tmp_path, monkeypatch):
    data = make_recording(tmp_path, "batch-meta")
    meta = os.path.splitext(data)[0] + ".sigmf-meta"
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    set_start_time(lib, entry_id, "2026-01-01T00:00:00+00:00")
    real_move = shutil.move

    def fail_meta(source, destination, *args, **kwargs):
        if str(source).endswith(".sigmf-meta"):
            raise OSError("simulated batch meta move failure")
        return real_move(source, destination, *args, **kwargs)

    monkeypatch.setattr(shutil, "move", fail_meta)
    res = lib.apply_retention(RetentionPolicy(max_age_days=30),
                              confirm=True, now=NOW)
    assert not res.ok and res.code == "partial_failure"
    assert res.data["moved"] == []
    assert res.data["failed"][0]["entry_id"] == entry_id
    assert os.path.exists(data) and os.path.exists(meta)
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "ok"


def test_apply_moves_to_trash_keeps_entry_and_trace(tmp_path):
    data = make_recording(tmp_path, "old")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    set_start_time(lib, entry_id, "2026-01-01T00:00:00+00:00")

    policy = RetentionPolicy(max_age_days=30)
    res = lib.apply_retention(policy, confirm=True, now=NOW)
    assert res.ok and res.code == "applied"
    moved = res.data["moved"]
    assert len(moved) == 1 and moved[0]["entry_id"] == entry_id
    assert not os.path.exists(data)                  # 原位置已移走
    assert os.path.exists(moved[0]["to"])            # 但在回收站里还在
    meta_trash = os.path.splitext(moved[0]["to"])[0] + ".sigmf-meta"
    assert os.path.exists(meta_trash)

    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "trashed"
    assert entry["trash_path"] == moved[0]["to"]
    assert entry["revision"] > 1
    listed = lib.list_entries().data["entries"]
    assert all(e["state"] != "trashed" for e in listed)
    records = lib.journal().data["records"]
    assert any(r["action"] == "retention_move" and r["entry_id"] == entry_id
               for r in records)


def test_stale_plan_is_rejected(tmp_path):
    for i in range(2):
        data = make_recording(tmp_path, f"s{i}")
        lib = RecordingLibrary(str(tmp_path))
        entry_id = lib.add_recording(data).data["entry_id"]
        set_start_time(lib, entry_id, "2026-01-01T00:00:00+00:00" if i == 0
                       else "2026-02-01T00:00:00+00:00")
    policy = RetentionPolicy(max_entries=1)
    plan = lib.plan_retention(policy, now=NOW).data

    extra = make_recording(tmp_path, "extra")
    lib.add_recording(extra)
    res = lib.apply_retention(policy, confirm=True, plan=plan, now=NOW)
    assert not res.ok and res.code == "plan_stale"
    assert os.path.exists(extra)
    assert lib.load().data["entries"][0]["state"] == "ok"


def test_age_basis_is_reported_honestly(tmp_path):
    lib = RecordingLibrary(str(tmp_path))
    recorded = make_recording(tmp_path, "with_meta")
    rid = lib.add_recording(recorded).data["entry_id"]

    orphan = str(tmp_path / "no_meta.sigmf-data")
    with open(orphan, "wb") as f:
        f.write(np.zeros(8, dtype=np.complex64).tobytes())
    oid = lib.add_recording(orphan).data["entry_id"]
    old_ts = datetime(2026, 9, 1, tzinfo=timezone.utc).timestamp()
    os.utime(orphan, (old_ts, old_ts))
    lib.reconcile(apply=True)          # 刷新外部改动后的文件 mtime
    # 记录时间的修正放在核对之后，避免被磁盘 meta 回填覆盖
    set_start_time(lib, rid, "2026-09-01T00:00:00+00:00")

    plan = lib.plan_retention(RetentionPolicy(max_age_days=30), now=NOW).data
    cands = {c["entry_id"]: c for c in plan["candidates"]}
    assert set(cands) == {rid, oid}
    assert cands[rid]["age_basis"] == "start_time"
    assert cands[oid]["age_basis"] == "file_mtime"   # 没有录制时间，如实标注依据


def test_max_entries_rule(tmp_path):
    lib = RecordingLibrary(str(tmp_path))
    ids = []
    for i in range(3):
        data = make_recording(tmp_path, f"e{i}")
        entry_id = lib.add_recording(data).data["entry_id"]
        ids.append(entry_id)
        set_start_time(lib, entry_id, f"2026-0{i + 1}-01T00:00:00+00:00")
    plan = lib.plan_retention(RetentionPolicy(max_entries=1), now=NOW)
    assert plan.ok and plan.code == "dry_run"
    got = [c["entry_id"] for c in plan.data["candidates"]]
    assert got == ids[:2]
    assert any("条目数" in r for r in plan.data["candidates"][0]["reasons"])


def test_missing_entries_are_listed_but_never_candidates(tmp_path):
    data = make_recording(tmp_path, "gone")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    set_start_time(lib, entry_id, "2025-01-01T00:00:00+00:00")
    os.remove(data)
    os.remove(os.path.splitext(data)[0] + ".sigmf-meta")
    lib.reconcile(apply=True)

    plan = lib.plan_retention(RetentionPolicy(max_age_days=1), now=NOW).data
    assert plan["candidates"] == []
    reasons = {u["entry_id"]: u["reason"] for u in plan["unavailable"]}
    assert reasons[entry_id] == "file_missing"
    res = lib.apply_retention(RetentionPolicy(max_age_days=1),
                              confirm=True, now=NOW)
    assert res.ok and res.code == "no_action"
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "missing"


def test_negative_policy_rejected(tmp_path):
    lib = RecordingLibrary(str(tmp_path))
    res = lib.plan_retention(RetentionPolicy(max_total_bytes=-1))
    assert not res.ok and res.code == "bad_param"


# ── 单条回收（M4 桌面「删除」入口的内核）────────────────────────────────

def test_trash_entry_requires_confirmation(tmp_path):
    data = make_recording(tmp_path, "one")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    res = lib.trash_entry(entry_id)
    assert not res.ok and res.code == "confirmation_required"
    assert os.path.exists(data)


def test_trash_entry_moves_file_to_trash_and_marks_entry(tmp_path):
    data = make_recording(tmp_path, "two")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    res = lib.trash_entry(entry_id, confirm=True, now=NOW,
                          trash_subdir="manual-test")
    assert res.ok and res.code == "applied"
    assert not os.path.exists(data)
    assert os.path.exists(res.data["to"])
    assert os.path.dirname(res.data["to"]).replace("\\", "/").endswith(
        "_trash/manual-test")
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "trashed"
    assert entry["trash_path"] == res.data["to"]
    # 默认列表不再显示回收站条目
    listed = lib.list_entries()
    assert all(e["entry_id"] != entry_id for e in listed.data["entries"])


def test_trash_entry_meta_failure_rolls_back_data(tmp_path, monkeypatch):
    data = make_recording(tmp_path, "meta-failure")
    meta = os.path.splitext(data)[0] + ".sigmf-meta"
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    real_move = shutil.move

    def fail_meta(source, destination, *args, **kwargs):
        if str(source).endswith(".sigmf-meta"):
            raise OSError("simulated meta move failure")
        return real_move(source, destination, *args, **kwargs)

    monkeypatch.setattr(shutil, "move", fail_meta)
    res = lib.trash_entry(entry_id, confirm=True, now=NOW)
    assert not res.ok and res.code == "io_error"
    assert os.path.exists(data)
    assert os.path.exists(meta)
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "ok"
    assert entry["trash_path"] is None


def test_trash_index_failure_does_not_claim_successful_rollback(
        tmp_path, monkeypatch):
    data = make_recording(tmp_path, "rollback-report")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    real_move = shutil.move

    def fail_data_rollback(source, destination, *args, **kwargs):
        if (str(destination) == data and
                os.path.basename(str(source)).startswith("rollback-report")):
            raise OSError("simulated data rollback failure")
        return real_move(source, destination, *args, **kwargs)

    def fail_write(*args, **kwargs):
        raise OSError("simulated index write failure")

    monkeypatch.setattr(shutil, "move", fail_data_rollback)
    monkeypatch.setattr(lib, "_write_doc_unlocked", fail_write)
    res = lib.trash_entry(entry_id, confirm=True, now=NOW)
    assert not res.ok and res.code == "io_error"
    assert "回滚未完成" in res.message
    assert "已回滚移动" not in res.message
    assert res.data["rollback_failed"]
    assert not os.path.exists(data)


def test_restore_entry_moves_data_and_meta_back_and_rechecks_state(tmp_path):
    data = make_recording(tmp_path, "restore-me")
    meta = os.path.splitext(data)[0] + ".sigmf-meta"
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    original = open(data, "rb").read()
    trashed = lib.trash_entry(entry_id, confirm=True, now=NOW,
                              trash_subdir="manual-test")
    assert trashed.ok
    trash_data = trashed.data["to"]

    restored = lib.restore_entry(entry_id, confirm=True)
    assert restored.ok and restored.code == "applied"
    assert restored.data["from"] == trash_data
    assert restored.data["to"] == data
    assert open(data, "rb").read() == original
    assert os.path.exists(meta)
    assert not os.path.exists(trash_data)
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "ok"
    assert entry["trash_path"] is None
    assert any(r["action"] == "restore_entry"
               for r in lib.journal().data["records"])


def test_restore_entry_refuses_to_overwrite_existing_file(tmp_path):
    data = make_recording(tmp_path, "conflict")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    trashed = lib.trash_entry(entry_id, confirm=True, now=NOW)
    assert trashed.ok
    with open(data, "wb") as f:
        f.write(b"user-data")

    res = lib.restore_entry(entry_id, confirm=True)
    assert not res.ok and res.code == "restore_conflict"
    assert open(data, "rb").read() == b"user-data"
    assert os.path.exists(trashed.data["to"])
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "trashed"
    assert entry["trash_path"] == trashed.data["to"]


def test_restore_entry_rolls_back_when_index_write_fails(tmp_path, monkeypatch):
    data = make_recording(tmp_path, "rollback")
    meta = os.path.splitext(data)[0] + ".sigmf-meta"
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    trashed = lib.trash_entry(entry_id, confirm=True, now=NOW)
    assert trashed.ok

    def fail_write(*args, **kwargs):
        raise OSError("simulated index write failure")

    monkeypatch.setattr(lib, "_write_doc_unlocked", fail_write)
    res = lib.restore_entry(entry_id, confirm=True)
    assert not res.ok and res.code == "io_error"
    assert "已回滚移动" in res.message
    assert not os.path.exists(data)
    assert not os.path.exists(meta)
    assert os.path.exists(trashed.data["to"])
    assert os.path.exists(os.path.splitext(trashed.data["to"])[0] +
                          ".sigmf-meta")
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "trashed"


def test_restore_entry_requires_confirmation_and_reports_missing_file(tmp_path):
    data = make_recording(tmp_path, "restore-guards")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    unconfirmed = lib.restore_entry(entry_id)
    assert not unconfirmed.ok and unconfirmed.code == "confirmation_required"
    trashed = lib.trash_entry(entry_id, confirm=True, now=NOW)
    assert trashed.ok
    os.remove(trashed.data["to"])
    os.remove(os.path.splitext(trashed.data["to"])[0] + ".sigmf-meta")

    res = lib.restore_entry(entry_id, confirm=True)
    assert not res.ok and res.code == "trash_file_missing"
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "trashed"
    assert entry["trash_path"] == trashed.data["to"]


def test_trash_entry_is_idempotent_and_not_found(tmp_path):
    data = make_recording(tmp_path, "three")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    assert lib.trash_entry(entry_id, confirm=True, now=NOW).ok
    again = lib.trash_entry(entry_id, confirm=True, now=NOW)
    assert not again.ok and again.code == "already_trashed"
    missing = lib.trash_entry("no-such-id", confirm=True, now=NOW)
    assert not missing.ok and missing.code == "not_found"


def test_trash_entry_missing_file_only_marks_index(tmp_path):
    """文件已不在：只标记已回收，trash_path 为空，不假装移动过。"""
    data = make_recording(tmp_path, "four")
    lib = RecordingLibrary(str(tmp_path))
    entry_id = lib.add_recording(data).data["entry_id"]
    os.remove(data)
    os.remove(os.path.splitext(data)[0] + ".sigmf-meta")
    res = lib.trash_entry(entry_id, confirm=True, now=NOW)
    assert res.ok and res.data["to"] == ""
    entry = next(e for e in lib.load().data["entries"]
                 if e["entry_id"] == entry_id)
    assert entry["state"] == "trashed"
    assert entry["trash_path"] in (None, "")


def _days(value):
    from datetime import timedelta
    return timedelta(days=value)
