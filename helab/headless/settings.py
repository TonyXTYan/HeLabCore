"""HeLab's settings as a headless run needs them (``RunSettings``), read only.

Read in the calling process, as the window reads its own, and sent to the reader as JSON, so the reader needs
neither QSettings nor ``helab.utils.constants``. Read again for every run: a change in HeLab's Settings applies
to the next one. A setting that can't be read is an error, never a default: a wrong fall distance gives a wrong
velocity that looks right.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
from typing import Any, Mapping

from helab.headless.errors import HeadlessError


@dataclass(frozen=True)
class RunSettings:
    """What a run takes from HeLab's settings.

    Attributes:
        store: The disk cache's store folder; "" when there is none to read (``store_note`` says why).
        store_note: Why the disk cache isn't read ("" when it is).
        policy: The cache policy ("" with an older store): with one, loads convert raw files as they read.
        lab_constants: Settings › Lab parameters: the values set there.
        txy_list: Settings' TXY priority list, as saved.
        profile: The detector profile HeLab converts with, whole.
        user_profiles: The user's detector profiles, whole.
        backend: The converter backend.
        temps: HeLab's temp folder.
        settle_seconds: How old a file must be to be read.
        ram_budget: HeLab's RAM budget (bytes).
        ram_limits: HeLab's RAM limits in percent.
        total_ram: The computer's RAM (bytes).
        deletable: What marking an original as deletable adds to its name.
    """
    store: str
    store_note: str
    policy: str
    lab_constants: Mapping[str, float]
    txy_list: tuple[str, ...]
    profile: Mapping[str, Any]
    user_profiles: tuple[Mapping[str, Any], ...]
    backend: str
    temps: str
    settle_seconds: float
    ram_budget: int
    ram_limits: Mapping[str, int] = field(default_factory=dict)
    total_ram: int = 0
    deletable: str = " (deletable)"

    def to_json(self) -> dict[str, Any]:
        """Plain values, for the reader."""
        return {**asdict(self), "txy_list": list(self.txy_list), "user_profiles": [dict(item) for item in self.user_profiles]}

    @staticmethod
    def from_json(value: Mapping[str, Any]) -> RunSettings:
        """The settings ``to_json`` gave."""
        return RunSettings(**{**value, "txy_list": tuple(value["txy_list"]), "user_profiles": tuple(value["user_profiles"])})


def read_run_settings() -> RunSettings:
    """HeLab's settings now. ``HeadlessError`` when they can't be read, when HeLab works offline, or when the
    disk cache's folder, which holds the folder constants, can't be reached."""
    from PyQt6.QtCore import QSettings

    from helab.convert.user_profiles import ProfileLibrary
    from helab.utils import constants
    from helab.utils.cache_move import read_record
    from helab.utils.cache_setting import store_v4_enabled
    from helab.utils.cache_store import LAYOUT_VERSION, store_root_for
    from helab.utils.lab_parameters import read_lab_constants, unusable_lab_constants
    from helab.utils.ram_limits import total_ram
    from helab.utils.settings_defaults import (CACHE_POLICY_SETTING, DELETABLE_SUFFIX_SETTING, SETTLE_SECONDS_SETTING, WORK_OFFLINE_SETTING,
                                               read_setting)
    from helab.utils.settings_store import app_settings
    from helab.utils.settle_time import DEFAULT_SETTLE_SECONDS, settle_seconds
    from helab.utils import store_v4, txy_sources
    settings = app_settings()
    settings.sync()
    if settings.status() != QSettings.Status.NoError:
        raise HeadlessError("settings", "HeLab's settings can't be read, so its constants aren't known.")
    if wrong := unusable_lab_constants(settings):
        raise HeadlessError("settings", f"The value saved for {', '.join(wrong)} in Settings › Lab parameters can't be used. Set it "
                                        "again, or restore its default.")
    if read_setting(settings, WORK_OFFLINE_SETTING, typed=True):
        raise HeadlessError("offline", "HeLab is set to Work Offline, so no data folder is read.")
    if read_record(constants.app_folder()) is not None:
        raise HeadlessError("cache", "A move of HeLab's disk cache isn't finished. Start HeLab once to finish it.")
    folder, refused, usable = constants.resolve_cache_dir(settings)
    if refused:
        # (Another folder would be used, without the folder constants kept in the saved one.)
        raise HeadlessError("cache", "HeLab's saved cache folder can't be used now, so its folder constants aren't known. "
                                     "Is its drive connected?")
    store, note = "", ""
    if not (usable and constants.DISK_CACHE_ENABLED):
        note = "HeLab's disk cache is off"
    else:
        layout = store_v4.LAYOUT if store_v4_enabled(settings) else LAYOUT_VERSION
        store = store_root_for(folder, layout)
        if not os.path.isfile(os.path.join(store, "records.sqlite")):
            if layout >= store_v4.LAYOUT and os.path.isfile(os.path.join(store_root_for(folder, LAYOUT_VERSION), "records.sqlite")):
                raise HeadlessError("cache", "HeLab hasn't started since it was updated, so its folder constants aren't in "
                                             "its new disk cache yet. Start HeLab once.")
            store, note = "", "HeLab has no disk cache yet"
    policy = str(read_setting(settings, CACHE_POLICY_SETTING, typed=True) or "")
    ram_limits = constants.read_ram_limits(settings)
    total = total_ram()
    try:
        library = ProfileLibrary(constants.profiles_folder()).profiles()
    except OSError:
        library = {}
    return RunSettings(
        store=store, store_note=note,
        policy=(policy if policy in store_v4.POLICIES else store_v4.DEFAULT_POLICY)
        if store and os.path.basename(store) == store_v4.DIRNAME else "",
        lab_constants=read_lab_constants(settings),
        txy_list=(txy_sources.parse_list(constants.read_txy_source(settings))
                  or txy_sources.list_of(txy_sources.DEFAULT_SOURCE)),
        profile=constants.read_convert_profile(settings).to_dict(),
        user_profiles=tuple(profile.to_dict() for profile in library.values()),
        backend=constants.read_convert_backend(settings), temps=constants.DIR_TEMPS,
        settle_seconds=settle_seconds(read_setting(settings, SETTLE_SECONDS_SETTING)) or DEFAULT_SETTLE_SECONDS,
        ram_budget=constants.read_ram_budget(settings, total), ram_limits=asdict(ram_limits), total_ram=total,
        deletable=str(read_setting(settings, DELETABLE_SUFFIX_SETTING, typed=True)))
