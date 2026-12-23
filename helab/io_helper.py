"""Isolated filesystem helper. Importing this module must not start Qt or Dash.

One JSON request on stdin, bounded JSON event batches on stdout. The parent may
kill this process when an OS filesystem call stalls; it never waits in the GUI.
This module is the process entry: it reads the request and dispatches it to its
operation in ``helab.io_ops``.
"""
from __future__ import annotations

import json
import sys
import time

from helab.io_ops import fingerprints
from helab.io_ops.admin import cache_admin, cache_move_job
from helab.io_ops.browse import list_folder
from helab.io_ops.clearing import cache_clear
from helab.io_ops.convert import convert_folder
from helab.io_ops.events import UnverifiedField
from helab.io_ops.fingerprints import DEFAULT_CHECK_LEVEL
from helab.io_ops.icons import folder_icons
from helab.io_ops.infra import Pause, SOURCE_GUARD, _end_trace, _guard, _isdir, _start_trace, emit
from helab.io_ops.listings import newest_root_folder, saved_list_folder
from helab.io_ops.live import live_check
from helab.io_ops.loading import load, read_cached
from helab.io_ops.results import result_find, result_save
from helab.io_ops.markers import (create_root, reassign_root, remove_root, save_marker_copy, verify_known_roots,
                                  verify_volumes)
from helab.io_ops.purge import cache_purge
from helab.io_ops.repoint import cache_repoint
from helab.io_ops.raw_fill import raw_fill
from helab.io_ops.save_held import save_held
from helab.io_ops.scanning import save_scan_history, save_subtrees, scan
from helab.io_ops.trace_check import trace_check
from helab.io_ops.zip_benchmark import zip_benchmark
from helab.io_ops.transfer import archive_copy, check as archive_check
from helab.utils import crash_file


# Operations that need the disk cache on: the app's ``IOService.CACHE_OPERATIONS`` and the two marker
# writes that update its ``roots`` (tests/test_helper_dispatch.py checks they agree).
CACHE_ONLY = ("cached", "saved_list", "invalidate", "subtree_save", "scan_history", "cache_admin", "roots_verify",
              "volumes_verify", "root_reassign", "root_remove", "result_find", "result_save", "raw_fill", "cache_purge",
              "cache_clear", "cache_repoint")


# Requests acting on the source folder they name (``path``, or an icon batch's ``paths``), which
# ``_guard`` checks first under tests; the others name a folder only as a cache key.
SOURCE_OPERATIONS = frozenset({"list", "icons", "scan", "details", "load", "root_create", "root_reassign",
                               "root_remove", "marker_save", "convert", "raw_fill",
                               "archive_check", "archive_copy", "zip_benchmark"})


# Work Offline (cache-only browsing): requests whose cache options say ``offline`` never run these;
# the app doesn't send them then (``IOService.OFFLINE_OPERATIONS``), and this refuses them anyway.
OFFLINE_REFUSED = SOURCE_OPERATIONS | {"resolve", "roots_verify", "cache_purge", "cache_clear", "cache_repoint",
                                      "invalidate"}


def main() -> None:
    started = time.monotonic()
    # A hard crash leaves every thread's Python stack in the app's logs folder; removed at a clean exit (LR-15).
    crash_file.start_for_helper()
    try:
        request = json.loads(sys.stdin.readline())
        operation = request["operation"]
        Pause.configure(request.get("control"))
        fingerprints.configure_settle(request.get("settle_seconds"))  # (The app's setting, Q33.7; first.)
        _start_trace(request)
        if operation in CACHE_ONLY and not request.get("cache"):
            raise ValueError("The disk cache is off for this session")
        if (operation in OFFLINE_REFUSED and (request.get("cache") or {}).get("offline")
                and not (operation == "load" and request.get("save"))):  # (A save asked for before: D3.)
            raise PermissionError(f"Working offline: {operation} reads source folders")
        if SOURCE_GUARD is not None and operation in SOURCE_OPERATIONS:
            for path in [request.get("path", ""), *request.get("paths", [])]:
                _guard(str(path))
        if operation == "drives":
            if sys.platform == "win32":
                import ctypes
                mask = ctypes.windll.kernel32.GetLogicalDrives()
                emit({"kind": "drives", "paths": [f"{chr(65 + i)}:\\" for i in range(26) if mask & (1 << i)]})
            else:
                raise OSError("Drive enumeration is only supported on Windows")
        elif operation == "resolve":
            for path in request["candidates"]:
                if path and _isdir(path, "resolve"):
                    emit({"kind": "resolved", "path": path})
                    break
            else:
                raise FileNotFoundError("No available default data folder")
        elif operation == "list":
            list_folder(request["path"], cache_options=request.get("cache"))
        elif operation == "saved_list" and request.get("resolve"):
            newest_root_folder(cache_options=request["cache"], verified_volumes=request.get("verified_volumes"))
        elif operation == "saved_list":
            saved_list_folder(request["path"], cache_options=request["cache"],
                              verified_volumes=request.get("verified_volumes"))
        elif operation == "icons":
            folder_icons(request["paths"])
        elif operation in ("scan", "details"):
            scan(request["path"], cache_options=request.get("cache"), manual=request.get("scan_manual", False),
                 automatic=request.get("automatic", False),
                 operation_id=request.get("scan_operation_id", ""), revision=request.get("scan_revision", 0))
        elif operation == "scan_history":
            save_scan_history(request["cache"], request["path"], request["outcome"], request.get("guard"),
                              verified_volumes=request.get("verified_volumes"))
        elif operation == "subtree_save":
            save_subtrees(request["cache"], request["records"],
                          verified_volumes=request.get("verified_volumes"))
        elif operation == "load" and request.get("live"):
            live_check(request["path"], request["output"], memory=request.get("memory"),
                       known=request.get("known"), since=request.get("live_since"),
                       identity=str(request.get("identity") or ""), seen=request.get("seen"),
                       check_level=str(request.get("check_level") or DEFAULT_CHECK_LEVEL),
                       listed_mtime=request.get("listed_mtime"), seen_names=request.get("seen_names"),
                       identity_root=request.get("identity_root"), recent=request.get("recent"),
                       txy=request.get("txy"), memory_origins=request.get("memory_origins"),
                       helab_since=request.get("helab_since"), unread=request.get("unread"))
        elif operation == "load" and request.get("save_memory") and request.get("held_dir"):
            save_held(request["path"], emit, request.get("cache"), request.get("held") or [],
                      request.get("held_problematic") or [], request["held_dir"],
                      identity=str(request.get("identity") or ""), identity_root=request.get("identity_root"),
                      no_cache=bool(request.get("no_cache")), recent=request.get("recent"),
                      output=request.get("output"), raw_times=request.get("held_raw_times"),
                      txy=request.get("txy"), held_txy=request.get("held_txy"))
        elif operation == "load":
            load(request["path"], request["output"], cache_options=request.get("cache"),
                 memory=request.get("memory"), base_signature=request.get("base_signature", ""),
                 expected=request.get("signature", ""), limits=request.get("limits"),
                 allow_large=bool(request.get("allow_large")), no_cache=bool(request.get("no_cache")),
                 full_check=bool(request.get("full_check")), cache_base=bool(request.get("cache_base")),
                 check_level=str(request.get("check_level") or DEFAULT_CHECK_LEVEL),
                 allow_missing=bool(request.get("allow_missing")), memory_check=request.get("memory_check"),
                 memory_raw_times=request.get("memory_raw_times"), txy=request.get("txy"),
                 memory_origins=request.get("memory_origins"))
        elif operation == "convert":
            convert_folder(request["path"], request)
        elif operation == "raw_fill":  # (Caching v2: a folder's raw files into store-v4's raw layers.)
            raw_fill(request["path"], request["cache"])
        elif operation == "archive_check":
            archive_check(request["path"], request["target"], compression=str(request.get("compression") or ""),
                          kinds=request.get("kinds"))
        elif operation == "archive_copy":  # (Copy a run folder, checked file by file.)
            archive_copy(request)
        elif operation == "zip_benchmark":  # (How each compression does on a run and a drive.)
            zip_benchmark(request)
        elif operation == "cached":
            read_cached(request["path"], request["output"], cache_options=request.get("cache"),
                        limits=request.get("limits"), allow_large=bool(request.get("allow_large")),
                        verified_volumes=request.get("verified_volumes"), txy=request.get("txy"))
        elif operation == "result_find":
            result_find(request["path"], request["output"], request.get("cache"), str(request["lookup"]),
                        str(request.get("family") or ""), verified_volumes=request.get("verified_volumes"))
        elif operation == "result_save":
            result_save(request["path"], request.get("cache"), request["blob_file"], lookup=str(request["lookup"]),
                        family=str(request.get("family") or ""), record=request["record"],
                        analysis_id=str(request["analysis_id"]), action=str(request["action"]),
                        computed_at=float(request["computed_at"]), guard=request["guard"],
                        verified_volumes=request.get("verified_volumes"), label=str(request.get("label") or ""))
        elif operation == "invalidate":
            # Clear loaded data cache: what the folder still has the files of goes (its layers and views too, S3-1);
            # its epochs are bumped, so a load started before can't save it back. The rest is asked about.
            cache_clear(request["cache"], "clear_folder", path=request["path"], temps=str(request.get("temps") or ""))
        elif operation == "cache_move":
            cache_move_job(request["move"])
        elif operation == "cache_purge":  # (Purge by age of what the folders, which it lists, still hold.)
            cache_purge(request["cache"], str(request["what"]), float(request["cutoff"]),
                        include_failures=bool(request.get("include_failures")), temps=str(request.get("temps") or ""))
        elif operation == "cache_clear":  # (A Clear of cached data, Make room or a lowered budget: it looks first.)
            cache_clear(request["cache"], str(request["action"]), temps=str(request.get("temps") or ""),
                        **request.get("params", {}))
        elif operation == "cache_repoint":  # (A moved run's cached data to its new folder, once the files match.)
            cache_repoint(request["cache"], str(request["old"]), str(request["new"]), only=request.get("only"),
                          original=bool(request.get("original")), temps=str(request.get("temps") or ""))
        elif operation == "cache_admin":
            cache_admin(request["cache"], request["action"], **request.get("params", {}))
        elif operation == "roots_verify":
            verify_known_roots(request["cache"], volume_ids=request.get("volume_ids"))
        elif operation == "volumes_verify":
            verify_volumes(request["cache"])
        elif operation == "trace_check":
            trace_check(request["temps"], request["folder"], emit)
        elif operation == "root_create":
            create_root(request["path"], request.get("cache"))
        elif operation == "root_reassign":
            reassign_root(request["path"], request["cache"], request["old_uuid"], request["keep"])
        elif operation == "root_remove":
            remove_root(request["path"], request["cache"], request["uuid"], request.get("location", ""))
        elif operation == "marker_save":
            save_marker_copy(request["path"], request["contents"], bool(request.get("replace")))
        else:
            raise ValueError(f"Unknown operation: {operation}")
        emit({"kind": "done"})
        _end_trace(started)
    except Exception as exc:
        _end_trace(started, str(exc))
        from helab.utils.data_roots import VolumeUnverified
        unverified: UnverifiedField = {"unverified": True} if isinstance(exc, VolumeUnverified) else {}
        emit({"kind": "error", "message": str(exc), **unverified})


if __name__ == "__main__":
    main()
