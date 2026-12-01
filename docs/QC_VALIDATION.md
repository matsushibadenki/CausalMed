# Expression QC and donor mapping validation

Date: 2026-11-05. Environment: macOS Tauri development app, 1380 × 900; Python 3.12.15, anndata 0.12.19. No source H5AD was modified.

## Inputs and provenance

| Input | Public source | SHA-256 | Observed shape |
|---|---|---|---|
| PBMC3k raw | [Scanpy's referenced H5AD](https://falexwolf.de/data/pbmc3k_raw.h5ad), documented in the [Scanpy loader](https://github.com/scverse/scanpy/blob/1.11.5/src/scanpy/datasets/_datasets.py) | `89a96f1beaa2dd83a687666d3f19a4513ac27a2a2d12581fcd77afed7ea653a1` | 2,700 cells × 32,738 genes |
| Kang 2018 | [Pertpy's referenced H5AD](https://exampledata.scverse.org/pertpy/kang_2018.h5ad), documented in the [Pertpy loader](https://pertpy.readthedocs.io/en/stable/_modules/pertpy/data/_datasets.html) | `e6a5adac64dcdeb36eaba27db49b63e0c64bb0ed4a64c6705971506b41c39830` | 24,673 cells × 15,706 genes |

Files are local test inputs in `/private/tmp/causalmed-pbmc3k-raw.h5ad` and `/private/tmp/causalmed-kang2018.h5ad`. They are not bundled with the application. Upstream URLs are mutable; the checksums identify the bytes actually tested. These are ingestion/QC examples, not IPF validation data or evidence of predictive superiority.

Metric definitions follow the usual [Scanpy QC measures](https://scanpy.readthedocs.io/en/1.10.x/generated/scanpy.pp.calculate_qc_metrics.html): per-cell total counts, number of features with positive counts, and percentage of counts in selected mitochondrial features. Computation is implemented directly with NumPy/SciPy and checked against an independent full-matrix calculation in tests.

## PBMC3k raw results

- Matrix `X`, feature index as gene symbols, case-insensitive `MT-` prefix: 13 mitochondrial features.
- Median total counts: 2,197. Median detected genes: 817. Median mitochondrial percentage: approximately 2.02964%.
- Initial example settings: min genes 200, max genes 6,000, min counts 0, no upper count limit, mitochondrial maximum 20%. Result: 2,699 retained candidates and 1 exclusion candidate.
- Native UI settings changed to max genes 2,500 and mitochondrial maximum 5%. Result: 2,638 retained candidates and 62 exclusion candidates. Histogram threshold markers updated with the saved settings.
- Three histograms and a retention summary were visually checked in the native app. These thresholds are test settings, not a universal filtering recommendation.

## Kang 2018 results

- Matrix `X` contains compatible nonnegative integer counts in the tested input. The matrix is stored in CSC form and is processed by column chunks.
- Initial example settings yield 24,562 retained candidates and 111 exclusion candidates.
- No feature matched `MT-`. Mitochondrial percentage is unavailable; the UI shows partial QC rather than reporting a false 0% value. Retention here reflects only the available count/gene rules.
- Native UI mapping: explicitly select `replicate`, then execute QC. The result has 8 donor labels and no missing donor IDs.
- The per-donor chart displays total and retained candidates. Example: `patient_1039` has 1,102 total cells and 992 retained candidates. Totals over donor groups agree with the whole-dataset result.
- After quitting and restarting the native app, the selected `replicate` mapping, thresholds, aggregate results, and reanalysis availability were restored.
- The labels are treated as supplied annotations. Mapping does not independently establish biological identity or replicate independence.

## Automated checks

Python tests cover dense/CSR/CSC H5ADs, duplicate sparse entries, overlapping exclusion masks, threshold equality, zero-count cells, nonfinite/negative/fractional values, missing mitochondrial features, explicit layer and gene-symbol selection, invalid settings, missing columns, changed source checksums, blank donor IDs, and preserving distinct stored donor labels. Public-file tests compare raw PBMC metrics with an independent full-matrix calculation and verify the Kang donor aggregates.

Rust tests supervise the actual embedded Python script and check metadata/QC persistence, donor-mapping reanalysis, source-reference restoration, stale checksum rejection, and existing cancellation/timeout/output-boundary behavior. Frontend tests cover language-key completeness for QC and worker errors.

```sh
PYTHONPATH=python \
CAUSALMED_TEST_H5AD=/private/tmp/causalmed-pbmc3k.h5ad \
CAUSALMED_TEST_RAW_H5AD=/private/tmp/causalmed-pbmc3k-raw.h5ad \
CAUSALMED_TEST_DONOR_H5AD=/private/tmp/causalmed-kang2018.h5ad \
.venv/bin/python -m unittest discover -s python/tests

CAUSALMED_TEST_H5AD=/private/tmp/causalmed-pbmc3k.h5ad \
CAUSALMED_TEST_DONOR_H5AD=/private/tmp/causalmed-kang2018.h5ad \
cargo test -p causalmed --lib -- --include-ignored
```

## Boundaries

QC leaves the original unchanged. Saved selections and separate retained-cell exports are now implemented; see [export validation](EXPORT_VALIDATION.md). Per-cell QC vectors and the expression matrix remain in Python; WebViews receive 32-bin histograms, aggregate rule counts, and at most 30 donor rows. Missing donors are counted but are not automatically excluded by expression QC. Gene symbols, mitochondrial prefix and matrix provenance need dataset-specific review. Integer-like values are required within an absolute tolerance of `1e-6`; this check cannot prove that a count matrix is unnormalized. An initial import requires a readable `X`; subsequent QC can select available raw/layer matrices. There is no doublet or ambient-RNA detection.

All new successful compatible QC runs retain immutable reports/settings/private source references, with a persisted selected-result pointer and history comparison. QC results are not yet connected to the M0 evaluator or included in legacy research JSON exports; portable project packages now include their complete archives. Native UI validation in this run covers macOS desktop; native narrow-window QA, Windows/Linux behavior and packaged Python distribution remain separate work.

## Cell-type composition after QC

In **Datasets → Expression QC**, select the donor column and a different cell-type annotation column, then run QC. Select a donor in **Cell types by donor** to see the number and percentage of retained cells with each source label. The denominator includes all retained cells for that donor, including unannotated cells. Retained cells missing a donor ID are reported separately. QC history records the selected columns and the counts. A run without a cell-type mapping keeps its existing report format.

The summary covers the selected source as a whole. To examine individual arms, export one cohort per arm and run QC on each export. The worker streams the two annotation columns against the saved selection criterion. The display supports an exact donor inventory of up to 30 labels, up to 64 cell-type labels among retained cells with known donors, and up to 200 UTF-8 bytes per label. A summary exceeding the limits shows its availability state and QC can still be saved. Source label spelling and nonblank whitespace are preserved.

On the public Kang file listed above, `replicate` and `cell_type` yielded 8 donors, 8 cell types and 24,562 retained cells. The mitochondrial metric is unavailable on this feature index. All 64 counts matched an independent AnnData/pandas cross-tabulation from the original count matrix and the count/gene cutoffs. For example, 290 of the 992 retained cells from `patient_1039` carry the deposited `CD14+ Monocytes` label (29.2%). Donor and cell-type labels are complete for these retained cells. The portable project integration verifies the saved composition, SHA-256 relinking and the expression matrix and annotations in the re-export.

The existing cohort exporter also separated the source by `label` while including all eight annotated cell types. Running QC on the two exported H5ADs reproduced the independent donor-by-type tables for `ctrl` (12,261 cells) and `stim` (12,301 cells). Each arm had eight donors and eight cell-type labels. These are within-study composition checks. Cross-study evaluation still requires comparable sampling and reviewed annotation semantics.

```sh
export CAUSALMED_TEST_DONOR_H5AD="$PWD/.worker-cache/test-data/kang2018.h5ad"
PYTHONPATH=python .venv/bin/python -m unittest discover -s python/tests -p test_cell_type_composition.py
# Optional new destination for the verified portable QC project
export CAUSALMED_KANG_QC_PACKAGE="$PWD/.worker-cache/test-data/kang-donor-composition.causalmed"
cargo test --locked -p causalmed --lib real_project_restore_relink_and_historical_export -- --ignored
```

## Comparing annotations from two QC histories

In one project, run expression QC on both H5ADs with a donor column and a cell-type column selected. Open **QC history**, pin a baseline and a candidate from different source files, then choose **Compare**. Select one deposited label from each history. Expand each donor list to inspect its count and its fraction of all retained cells from that donor. Save the review as equivalent, distinct or uncertain and record a source or rationale. Selecting a saved pair restores its decision. Reversing the baseline and candidate refers to the same review.

Each record identifies both QC runs, both manifest SHA-256 digests and the exact original label strings. Old projects open with an empty review list. A missing or incomplete composition requires a new QC run with the appropriate columns. The workflow does not pool cells, infer equivalent labels or mark a study eligible for model evaluation.

The integration check uses the public Kang and Heart files in the [two-study recipe](QUICKSTART.md#two-study-donor-evaluation). Kang contributed 24,562 retained cells from eight donors across eight labels. Heart contributed 20,000 cells from fourteen donors across thirteen labels. All 246 donor-by-label counts matched an independent pandas cross-tabulation of the original annotations restricted to the archived retained masks. The example records “CD4 T cells” and “Lymphoid” as uncertain to exercise software behavior across annotation granularities. All per-donor counts and the saved review survive a project round trip including a trashed and restored QC history. Recomparison works with both original paths disconnected.

```sh
export CAUSALMED_PYTHON="$PWD/.venv/bin/python"
export CAUSALMED_TEST_DONOR_H5AD=/absolute/path/to/kang2018.h5ad
export CAUSALMED_TEST_HEART_H5AD=/absolute/path/to/hca_subsampled_20k.h5ad
cargo test -p causalmed public_cell_type_review_roundtrip -- --ignored --nocapture
```

Set `CAUSALMED_CELL_TYPE_PACKAGE` to a new absolute file path to keep a portable copy with both QC histories active.
