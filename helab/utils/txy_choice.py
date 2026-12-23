"""What a load is told about TXY (its ``txy`` options), from the choices in force: the window's
(``FolderCache.with_txy``) and a headless run's (``helab.headless.settings``) are made by this one
function, so both read a run's shots from the same files.

The choices: Settings' TXY list, the folder's own, the profile HeLab converts with and the user's
profiles (``helab.utils.txy_sources`` explains lists, sources and tags). No Qt and no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Any, Iterable, Mapping, TYPE_CHECKING

from helab.utils import txy_sources

if TYPE_CHECKING:
    from helab.convert.profile import DetectorProfile


def profile_options(profile: DetectorProfile) -> dict[str, Any]:
    """A profile as a load's options: its content hash, file tag, and name, version and calibrated."""
    from helab.convert.profile import file_tag
    return {"profile_hash": profile.content_hash(), "profile_tag": file_tag(profile),
            "profile": {"name": profile.name, "version": profile.version, "calibrated": profile.calibrated}}


def by_tag(profiles: Iterable[DetectorProfile]) -> dict[str, dict[str, Any]]:
    """The user's profiles as options, by file tag."""
    return {str(options["profile_tag"]): options for options in map(profile_options, profiles)}


@dataclass(frozen=True)
class TxyChoices:
    """The choices a load follows.

    Attributes:
        tab_list: Settings' TXY list (what tabs and Live load), as saved.
        conversion: The profile HeLab converts with.
        user_profiles: The user's profiles as options, by tag (``by_tag``).
        folder_list: The folder's own TXY list; None when it follows Settings'.
        backend: The converter backend a shot made from its raw file runs on.
        convert_on_read: Whether loads convert raw files that have no TXY as they read (store-v4).
    """
    tab_list: txy_sources.Entries
    conversion: DetectorProfile
    user_profiles: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    folder_list: txy_sources.Entries | None = None
    backend: str = ""
    convert_on_read: bool = False

    def conversion_options(self) -> dict[str, Any]:
        """The conversion profile as a load's options (``Conversion``'s entry)."""
        return profile_options(self.conversion)

    def profile_for_tag(self, tag: str) -> dict[str, Any] | None:
        """A list entry's tag as options: the conversion profile's, else a built-in's, else the user's."""
        from helab.convert.profile import BUILTIN_PROFILES, file_tag
        for profile in (self.conversion, *BUILTIN_PROFILES.values()):
            if file_tag(profile) == tag:
                return profile_options(profile)
        return self.user_profiles.get(tag)

    def known_profiles(self) -> dict[str, dict[str, Any]]:
        """The conversion profile and the user's by tag, for a load's last fallback (the built-ins the
        helper knows itself)."""
        found = {tag: {"profile_hash": item["profile_hash"], "profile": item["profile"]}
                 for tag, item in self.user_profiles.items()}
        conversion = self.conversion_options()
        found[str(conversion["profile_tag"])] = {"profile_hash": conversion["profile_hash"],
                                                 "profile": conversion["profile"]}
        return found


def load_options(choices: TxyChoices, given: Mapping[str, Any] | None = None, *, store: str = "", temps: str = "",
                 key: str = "") -> dict[str, Any]:
    """A load's ``txy`` options, complete: the source, its profile (hash, tag, name, version and
    calibrated: the conversion profile's unless given), the lists to fall back to, HeLab's folders and
    the folder's root key.

    Args:
        choices: The choices in force.
        given: What the caller asked for: a plot's own ``list``, or a source and profile. None: the
            tab's choice (the folder's own list, else Settings').
        store: The disk cache's store folder ("": the cache is off).
        temps: HeLab's temp folder.
        key: The folder's ``root://`` key ("": none known).
    """
    txy = dict(given or {})
    # A plot's own list (its entries as saved, ``Conversion`` among them).
    listed = txy.pop("list", None)
    # Asked for no choice: the tab's.
    txy.setdefault("tab", listed is None and not txy.get("source") and not txy.get("profile_hash"))
    conversion = choices.conversion_options()
    if not txy.get("profile_hash"):
        txy.update(conversion)
    txy["conversion"] = dict(conversion)  # (``Conversion``'s profile, whatever the list resolved to.)
    # A list of several entries falls back to the levels above it (a plot's: the folder's own list, then
    # Settings'; a folder's own: Settings'), then to any TXY in the folder (the helper's last stages).
    own, tab, lookup = choices.folder_list, choices.tab_list, choices.profile_for_tag
    above: list[str] = []
    if listed is not None:
        txy = txy_sources.with_list(txy, txy_sources.valid_list(listed) or tab, lookup)
        above = [*(own or ()), *tab]
    elif txy["tab"]:
        txy = txy_sources.with_list(txy, own or tab, lookup)
        above = list(tab) if own is not None else []
    if above:
        txy["fallback"] = txy_sources.items_of(txy, list(dict.fromkeys(above)), lookup)
    txy["known"] = choices.known_profiles()
    if "profile_def" not in txy and conversion["profile_hash"] == str(txy["profile_hash"]):
        # The conversion profile whole: a user profile then converts from raw too (the built-ins the helper
        # knows itself; another user profile's TXY is read from its text).
        txy["profile_def"] = choices.conversion.to_dict()
    if choices.convert_on_read:
        txy.setdefault("on_read", True)
    txy.setdefault("backend", choices.backend)
    source = (txy_sources.source_text(txy.get("source"))
              or str(txy_sources.with_list(conversion, tab, lookup)["source"]))
    txy.update({"source": source, "profile_hash": str(txy["profile_hash"]),
                "profile_tag": str(txy.get("profile_tag") or ""),
                "cache_base": os.path.dirname(os.path.abspath(store)) if store else "",
                "cache_directory": store, "temps": temps, "key": key})
    return txy
