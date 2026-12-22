# To do

Ideas, unfinished work and tests for KUL_FWT. Remove an entry when it is done and
describe the change in `CHANGELOG.md`. No participant names, IDs or local paths here.
Background and reasons:
[recipe audit and roadmap](KUL_FWT_dev_work/2026-08-08_recipe_audit_and_roadmap.md).

## To finish

- **Recipes:** a `mode` column (roadmap 5.4), and the deep white matter exclusion that
  `CCing` and `TCing` still carry (5.3).
- **Model bundles** for the DRT and `PyT_SMA`: regenerate them with the corrected recipes.

## Tests to run

- Tracking of the corpus callosum and fornix bundles with the new `Fx_aseg` in a few
  recon-all-clinical subjects.
- Bundles from the labels of the JLF-volume parcellation (KUL_NIS and KUL_VBG).

## Ideas

- **Bundles assembled from a connectome** (roadmap 6).
- **Help text:** `KUL_FWT_SCs_TCKs.py` and `KUL_FWT_TCKsm_cap.py` should print a guide
  without options and with `-h`.
