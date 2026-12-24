"""The packaged app bundles the files HeLab looks up beside its package (R-12): HeLab.spec's
``datas``, read without running PyInstaller."""
from __future__ import annotations

import ast
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def spec_datas() -> set[tuple[str, str]]:
    """``Analysis(datas=[(str(ROOT / '<source>'), '<folder in the bundle>'), …])``, the plain entries."""
    tree = ast.parse((ROOT / "HeLab.spec").read_text(encoding="utf-8"))
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name) and node.func.id == "Analysis")
    datas = next(keyword.value for keyword in call.keywords if keyword.arg == "datas")
    assert isinstance(datas, ast.List)
    found = set()
    for entry in datas.elts:
        assert isinstance(entry, ast.Tuple)
        source, target = entry.elts
        if (isinstance(source, ast.Call) and isinstance(source.args[0], ast.BinOp)
                and isinstance(source.args[0].right, ast.Constant) and isinstance(target, ast.Constant)):
            found.add((str(source.args[0].right.value), str(target.value)))
    return found


def test_the_window_icon_is_bundled_where_the_window_looks_for_it() -> None:
    # HelabMainWindow looks in helab/resources beside the package (R-12): the bundle's helab/resources.
    assert ("helab/resources/ai-icon.icns", "helab/resources") in spec_datas()
    assert (ROOT / "helab" / "resources" / "ai-icon.icns").is_file()


def test_the_agent_server_is_bundled_with_what_it_reads() -> None:
    """Its example is read as a file; its plugin is named in the app, where pyproject.toml's entry points aren't."""
    from helab.plugins.registry import BUILT_IN
    assert ("helab_agent/example.py", "helab_agent") in spec_datas()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert BUILT_IN and project["entry-points"]["helab.plugins"] == BUILT_IN
    spec = (ROOT / "HeLab.spec").read_text(encoding="utf-8")
    assert "name='helab-agent'" in spec and "console=True" in spec


def test_every_bundled_file_exists() -> None:
    for source, _ in spec_datas():
        if any(mark in source for mark in "*?["):
            # A glob (PyInstaller takes one): it must match files.
            matches = sorted(ROOT.glob(source))
            assert matches and all(path.is_file() for path in matches), source
        else:
            assert (ROOT / source).is_file(), source


def test_the_builtin_profiles_are_bundled_and_packaged() -> None:
    """``profile.builtin_files`` reads them from the package (A10.3): the frozen app's and a wheel's."""
    from fnmatch import fnmatch
    assert ("helab/convert/builtin_profiles/*.json", "helab/convert/builtin_profiles") in spec_datas()
    files = sorted((ROOT / "helab" / "convert" / "builtin_profiles").glob("*.json"))
    assert len(files) == 5
    patterns = package_data()["helab.convert"]
    assert all(any(fnmatch(f"builtin_profiles/{path.name}", pattern) for pattern in patterns) for path in files)


def package_data() -> dict[str, list[str]]:
    """pyproject.toml's ``[tool.setuptools.package-data]``."""
    tool = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]
    return {str(package): [str(pattern) for pattern in patterns]
            for package, patterns in tool["setuptools"]["package-data"].items()}


def test_a_wheel_carries_the_window_icon_too() -> None:
    """``pip install`` (a wheel) as well as the packaged app: the icon is package data of helab.resources."""
    from fnmatch import fnmatch
    patterns = package_data()["helab.resources"]
    assert any(fnmatch("ai-icon.icns", pattern) for pattern in patterns)
    assert not any(fnmatch("Beatunes.icns", pattern) for pattern in patterns)  # (Unused: not shipped.)


def test_the_tabler_icons_are_bundled_and_packaged() -> None:
    """``tabler_icons.render`` reads each SVG beside its module: the frozen app's and a wheel's, licence too."""
    from fnmatch import fnmatch
    from helab.resources.tabler_icons import FilledIcon, OutlineIcon, TABLER_DIR
    datas = spec_datas()
    patterns = package_data()["helab.resources"]
    assert ("helab/resources/tabler/LICENSE", "helab/resources/tabler") in datas
    assert any(fnmatch("tabler/LICENSE", pattern) for pattern in patterns)
    for kind, icons in (("outline", list(OutlineIcon)), ("filled", list(FilledIcon))):
        assert (f"helab/resources/tabler/{kind}/*.svg", f"helab/resources/tabler/{kind}") in datas
        for icon in icons:
            assert (TABLER_DIR / kind / icon.value).is_file(), icon
            assert any(fnmatch(f"tabler/{kind}/{icon.value}", pattern) for pattern in patterns), icon


def test_synthetic_shots_ship_in_both_installers() -> None:
    folder = "helab/resources/examples/Synthetic shots"
    assert (f"{folder}/d_txy_forc*.txt", folder) in spec_datas()
    assert "examples/Synthetic shots/d_txy_forc*.txt" in package_data()["helab.resources"]
    assert sorted(p.name for p in (ROOT / folder).glob("d_txy_forc*.txt")) == [
        f"d_txy_forc{i}.txt" for i in (1, 2, 3)]
