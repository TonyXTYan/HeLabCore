"""The atom's mass set for one folder or one plot: a He-3 cloud's temperature and recoil unit read right there, and
He-4 folders exactly as before (T = m σ_v² / k_B and v_rec = h / (λ m): with He-4's mass a He-3 cloud reads
4.0026/3.0160 = 1.327 times too hot, its recoil 0.754 times too slow)."""
from __future__ import annotations

import math

import numpy as np
import pytest
import scipy.constants as codata
from pytestqt.qtbot import QtBot

from helab.analysis import constant_layers as layers
from helab.analysis.dataset_view import DatasetView
from helab.analysis.physics import DEFAULTS, HE3_MASS_U, HE4_MASS_U, TABLE, resolve, thermal_temperature
from helab.analysis.result_cache import digest, lookup_key
from helab.analysis.velocity import recoil_velocity
from helab.scripts.dld import basic_plots, correlations_plot, shot_trends, velocity_distributions
from helab.views.FolderConstantsDialog import FolderConstantsDialog
from test_folder_constants import A, ROOT, RUN, SHOT, admin, frozen

HE3 = TABLE["mass"].presets["He-3"]
RATIO = HE4_MASS_U / HE3_MASS_U
PLOT_HE3 = {layers.source_name("mass"): "He-3"}


def test_the_isotopes_masses() -> None:
    # A neutral atom: the nucleus and two electrons, less the electrons' binding energy (79.005 eV).
    electrons = 2 * codata.value("electron mass in u") - 79.005 / codata.value("atomic mass constant energy equivalent in MeV") * 1e-6
    assert HE3_MASS_U == pytest.approx(codata.value("helion mass in u") + electrons, rel=1e-9)
    assert HE4_MASS_U == pytest.approx(codata.value("alpha particle mass in u") + electrons, rel=1e-9)
    assert HE3 == HE3_MASS_U * codata.atomic_mass and TABLE["mass"].presets["He-4"] == TABLE["mass"].value == DEFAULTS.mass
    assert RATIO == pytest.approx(1.3271, abs=1e-4)


def test_a_he3_cloud_at_300_nk_reads_300_nk_with_its_mass() -> None:
    sigma_v = math.sqrt(codata.k * 300e-9 / HE3)
    assert thermal_temperature(sigma_v, resolve(folder={"mass": HE3})) == pytest.approx(300e-9)
    assert thermal_temperature(sigma_v, DEFAULTS) == pytest.approx(398.1e-9, abs=0.1e-9)
    assert recoil_velocity(resolve(folder={"mass": HE3})) / recoil_velocity(DEFAULTS) == pytest.approx(RATIO)


def he3_view(temperature: float = 300e-9) -> DatasetView:
    from test_correlations_plot import view_of
    rng = np.random.default_rng(3)
    g, h = DEFAULTS.g, DEFAULTS.fall_distance
    shots = {}
    for shot in range(1, 5):
        v = rng.normal(0, math.sqrt(codata.k * temperature / HE3), (10_000, 3))
        t = (v[:, 0] + np.sqrt(v[:, 0] ** 2 + 2 * g * h)) / g
        shots[shot] = np.column_stack([t + 1.5, v[:, 1] * t, v[:, 2] * t])
    return view_of(shots)


def test_a_folders_mass_reaches_the_fits_the_recoil_unit_and_the_saved_results_key() -> None:
    from test_histogram_fits import run as histograms
    view = he3_view()
    fit = {"fit_x": True, "fit_t": True}
    wrong, folder, plot = (histograms(view, {**fit, **values}, given) for values, given in (
        ({}, {}), ({}, {"folder": {"mass": HE3}}), (PLOT_HE3, {})))
    for axis in (0, 1):
        found = folder.data.fits[axis].temperature
        assert abs(found.value - 300e-9) < 4 * found.se and found.se < 1e-8
        assert wrong.data.fits[axis].temperature.value / found.value == pytest.approx(RATIO)
        assert plot.data.fits[axis].temperature.value == found.value
    assert folder.resolved_constants is not None and folder.resolved_constants.origins["mass"] == "folder"
    assert "m = He-3, 5.00823e-27 kg (folder)" in folder.describe()
    assert "m = He-3, 5.00823e-27 kg (this plot)" in plot.describe()
    assert "m = 6.64648e-27 kg (default)" in wrong.describe()
    assert len({digest(result.reuse_key()) for result in (wrong, folder, plot)}) == 3


def test_velocities_in_recoils_follow_the_mass() -> None:
    from test_velocity_distributions import run as velocities
    view, unit = he3_view(), {"velocity_unit": "ħk/m"}
    he4, he3 = velocities(view, unit), velocities(view, unit, {"mass": HE3})
    assert he4.data.factor == recoil_velocity(DEFAULTS)
    assert he3.data.factor / he4.data.factor == pytest.approx(RATIO)
    assert velocities(view, {**unit, **PLOT_HE3}).data.factor == he3.data.factor


def test_a_saved_correlation_isnt_found_again_once_the_mass_changes() -> None:
    from test_correlations_plot import FOLDER, context_of
    view = he3_view()
    before, same = (digest(lookup_key(context_of(view))) for _ in range(2))
    folder = digest(lookup_key(context_of(view, folder={**FOLDER, "mass": HE3})))
    plot = digest(lookup_key(context_of(view, PLOT_HE3)))
    assert before == same and len({before, folder, plot}) == 3


def test_shot_trends_temperatures_follow_the_plots_mass() -> None:
    from test_shot_trends import run as shot_run
    view = he3_view()
    he4, he3 = (shot_run(view, {"show_temperatures": True, "method": "Gaussian fit", **values}) for values in ({}, PLOT_HE3))
    for axis in range(3):
        assert he4.temperatures[axis].values / he3.temperatures[axis].values == pytest.approx(RATIO)


@pytest.mark.parametrize("module", [basic_plots.TxyHistograms, correlations_plot.Correlations,
                                    shot_trends.ShotTrends, velocity_distributions.VelocityDistributions])
def test_every_plot_that_uses_the_mass_offers_it(module: type) -> None:
    script = module()
    [choice] = [spec for spec in script.parameters("Plot") if spec.name == "const.mass.from"]
    assert choice.default == layers.USE_LAYERS and choice.choices == (layers.USE_LAYERS, "He-4", "He-3", layers.SET_HERE)
    assert "mass" in script.constant_keys("Plot")


def test_plot_choices_resolve_by_name_or_value() -> None:
    chosen = {layers.source_name("mass"): "He-4"}
    resolved = layers.resolve_for_run(chosen, None, {"mass": HE3})  # The He-4 cloud of a He-3 folder.
    assert resolved.mass == DEFAULTS.mass and resolved.origins["mass"] == "plot"
    typed = {layers.source_name("mass"): layers.SET_HERE, layers.value_name("mass"): 5e-27}
    assert layers.plot_overrides(typed) == {"mass": 5e-27}
    assert layers.plot_overrides({layers.source_name("mass"): "He-5"}) == {}
    assert layers.value_text("mass", 5e-27) == "5e-27 kg" and layers.value_text("mass", DEFAULTS.mass) == "6.64648e-27 kg"


def test_the_folder_dialog_sets_the_mass_by_atom(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    service, cache = frozen(monkeypatch)
    try:
        cache.data_roots[ROOT] = (A, "root")
        dialog = FolderConstantsDialog(RUN, cache)
        qtbot.addWidget(dialog)
        combo, box = dialog.presets["mass"], dialog.editors["mass"]
        assert combo.currentText() == "He-4" and not combo.isEnabled() and dialog.source_text("mass") == "default"
        assert dialog.values() == {}  # Nothing set: runs use today's mass.
        dialog.set_here["mass"].setChecked(True)
        assert combo.isEnabled()
        combo.setCurrentText("He-3")
        combo.activated.emit(combo.currentIndex())
        assert box.value() == pytest.approx(HE3) and dialog.values()["mass"] == pytest.approx(HE3, rel=1e-9)
        box.setValue(5e-27)
        assert combo.currentText() == "other"
        box.setValue(HE3)
        assert combo.currentText() == "He-3"
        dialog.save()
        assert admin(service, "constants").payload["params"]["values"]["mass"] == pytest.approx(HE3, rel=1e-9)
        assert cache.effective_folder_constants(SHOT)["mass"] == pytest.approx(HE3, rel=1e-9)
        # A subfolder inherits it.
        below = FolderConstantsDialog(SHOT, cache)
        qtbot.addWidget(below)
        assert below.source_text("mass").startswith("inherited from") and below.presets["mass"].currentText() == "He-3"
    finally:
        service.shutdown()
