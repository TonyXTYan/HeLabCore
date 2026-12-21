# Share scripts and detector profiles

HeLab runs without a shared repository. To give several people the same starting point,
keep a local copy of a shared folder on each computer. A ZIP works. If you want review and
revision history, create a private repository of your own and clone it locally.

## Prepare the folder

```text
my-lab/
    README.md
    scripts/
        mean_t.py
    profiles/
        detector-a.json
```

Use the [mean arrival time example](write-a-script.md#a-complete-example) for `mean_t.py`.
For the JSON file, duplicate a detector profile in **Settings › TXY converter**, give the
copy a unique name, check the calibration and export the copy. Preserve the exported filename.
In your README record the HeLab version, detector and applicable dates, lab parameters with
units, extra Python packages and a reference result. Keep private data and credentials out
of shared examples.

## Connect each computer

1. Install [HeLab](../getting-started/install.md) independently. The app does not fetch
   or sync the group's repository.
2. Review the Python files before loading them. **Load Scripts…** in the **Scripts** panel runs Python
   code, including top-level statements during the test import. Select only the trusted
   `scripts/` folder. The loader scans its direct Python files. Add other folders separately.
3. Under **Settings › TXY converter › Profiles**, choose **Import…** for the JSON file.
   Select the intended conversion profile and check [which TXY the tab reads](convert-txy.md#which-txy-helab-reads).
   The imported profile is a local copy.
4. Enter the agreed [lab parameters](../reference/settings.md#lab-parameters) on that
   computer. Check for overrides on the folder and plot.
5. Open a known dataset and, in the **Scripts** panel's **My scripts** group,
   click **Plot** beside **Mean arrival time**. Compare with
   the group's reference result. Record the version and profile hash used.

## After an update

Check the changes before updating a trusted folder. HeLab remembers local script folders
and can import them again at startup. Click **Reload** to pick up script changes. For a
revised calibration, export a distinctly named profile, import it on each computer and
check which profile is selected. Replacing a shared JSON file does not update existing copies.

If the import check times out on first use, try **Reload** after startup. If the problem
persists, inspect the error in the Scripts panel. Keep expensive setup out of module imports.

If a script needs a package missing from a compiled app, use a Python installation of
HeLab and install the package into that same environment. A separate Python installation
does not add modules to the packaged app.
