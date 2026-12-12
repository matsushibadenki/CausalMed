# Real-H5AD scalar outcome validation — 2026-11-06

This increment connects captured source/QC/donor cohorts to a read-only scalar count-outcome inspection and a guarded donor-level M0 baseline. Public data verifies implementation behavior. It does not validate biological donor identity, cross-study assay comparability, clinical predictions, IPF generalization or model superiority.

## Public input and reference calculation

Input: [Kang 2018 distributed through Pertpy](https://exampledata.scverse.org/pertpy/kang_2018.h5ad), 24,673 cells × 15,706 genes; SHA-256 `e6a5adac64dcdeb36eaba27db49b63e0c64bb0ed4a64c6705971506b41c39830`. Test roles were `replicate` for donor, `cell_type` for condition and `label` for perturbation. QC retained 24,562 cells and excluded 111. Missing mitochondrial features leave QC partial.

For exact variable-index ID `ISG15`, the worker read the original count matrix and calculated `log1p(ISG15 count / captured library count × 10,000)` for retained cells, then averaged within each original donor. An independent full-matrix Python reference used original matrix row sums and the saved mask, agreeing within absolute tolerance `2e-6`. The larger full-matrix read occurred only in the test reference process; the application worker reads one feature in row chunks.

| Original donor | Retained cells | Observed mean log1p CP10K |
| --- | ---: | ---: |
| patient_101 | 2,024 | 2.760639 |
| patient_1015 | 5,090 | 2.666557 |
| patient_1016 | 3,358 | 2.555077 |
| patient_1039 | 992 | 3.084243 |
| patient_107 | 1,042 | 2.612206 |
| patient_1244 | 3,343 | 2.102712 |
| patient_1256 | 4,134 | 2.522846 |
| patient_1488 | 4,579 | 2.506111 |

These mixed-condition means are software-verification observations, not treatment effects. No provenance, measurement or biological identity review was invented to obtain a public-data score. M0 correctly saved abstention with null metrics for partial QC, unresolved semantics/partition, insufficient independent split donors and unreviewed measurement comparability.

## Verified behavior

| Contract | Evidence |
| --- | --- |
| Exact feature selection | Python tests compare dense/CSR/CSC donor means and feature-space digests; absent IDs produce blocked rows |
| Input integrity | Worker hashes source and immutable QC files, matches original cell IDs, retained count and donor census; changed source/selection tests return no donor values |
| Feature alignment | Rust requires equal full feature-ID-set digests/counts and matrix roles; mismatches abstain |
| Donor weighting | Synthetic core fixtures produce control mean 1.5 and MAE 2.0 with two independent train controls and two test donors. More cells do not increase donor weight; repeated common IDs and overlap block scoring |
| Fresh gates | Real integration rechecks eligibility after moving QC to trash: an existing inspection cannot bypass `qc_unavailable`, and no score is emitted |
| Review freshness | Measurement review binds to the complete context; changed feature specifications reject old inspections and require review/reinspection |
| Persistence | Frozen source metadata, QC observations, donor mappings, feature spec, result and evidence survive core restoration. Successful score fields are recomputed during validation; a forged MAE is rejected |
| Portable project | Real integration saves and validates a package containing inspection and abstention snapshots, including historical QC references; absent bindings initially block reading |
| Reconnection | Relocating and SHA-reconnecting the original after restore permits the same eight-donor inspection |
| Project separation | Project B has no plan-derived reports or cohorts from A; it cannot construct A's inspection jobs |
| Lifecycle | Outcome-specific tests exercise timeout, cancellation and malformed output; child is reaped and previous outcome/selected QC are preserved |
| Limits | Eight reports / 1 MiB, 32 cohorts / 96 KiB context, 30 donors per cohort. Limit failures are atomic and never prune reports |
| Original preservation | The original public H5AD SHA remains unchanged after inspection, package restoration and reinspection |

## Native visual QA

The tested flow was: `tauri://localhost` Benchmark → save exact `ISG15`/`_index` plan → inspect expression → select original source → display eight donor bars → run guarded M0 → see saved abstention reasons → reselect the observation snapshot.

Environment: macOS native debug Tauri/WebView, Python 3.12 / anndata 0.12.19, Node 22.17.1. Browser skill was unavailable; Computer Use exercised the actual app and Rust IPC, rather than a browser mock of research state. At 1380 × 900 and 1024 × 1245, meaningful content rendered without a framework overlay, fields and buttons remained readable, graphs aligned with donor labels/counts and history selection updated the visible result. Native console logs were not instrumented. Screenshots were saved outside the repository at `/private/tmp/causalmed-real-outcome-desktop.jpg` and `/private/tmp/causalmed-real-outcome-narrow.jpg`.

The native project also contained a previously exported stimulated H5AD whose temporary original was no longer present. Inspection saved a blocked row for that child and actual donor summaries for the connected original. It did not manufacture a child result or mark the full plan eligible. A brief project-busy banner on immediate post-launch document refresh was identified during QA; inspection now refreshes worker status immediately and waits for the committed document event before reloading research state.

After the user unlocked the Mac, the final debug app was quit and relaunched successfully. The ISG15 plan, saved observation and saved abstention were restored at revision 51. English and Simplified Chinese fields, controls and abstention reasons rendered correctly at 1380 × 900; the app was returned to Japanese. A fresh inspection at revision 55 reproduced all eight donor means and cell counts, selected the connected original automatically, and did not show the transient project-busy banner. Additional screenshots are `/private/tmp/causalmed-real-outcome-en.jpg`, `/private/tmp/causalmed-real-outcome-zh.jpg` and `/private/tmp/causalmed-real-outcome-final-ja.jpg`. The 720-pixel minimum native width and Windows/Linux rendering remain unverified. Native 1024-pixel QA improves coverage but does not clear the previous cohort-definition task's pending narrow-layout checks.

## Checks

- `npm run build` and debug macOS `.app` bundle: passed.
- `npm test`: 20 passed, including EN/JA/简体中文 evaluation label/error key coverage.
- `cargo test -p causalmed-core --offline`: 22 passed.
- `cargo test -p causalmed --offline`: 27 passed, 9 opt-in public-file tests ignored; includes the 10,000-history index/package regressions.
- Explicit `evaluation::tests::public_scalar_outcome_restore_relink_abstention_and_project_isolation -- --ignored --nocapture`: passed with public Kang input, independent expression reference, QC trash gate and restore/relink checks.
- `cargo check -p causalmed --offline`: passed. Existing dependency `block v0.1.6` has a Rust future-compatibility warning.
- `CAUSALMED_TEST_DONOR_H5AD=... PYTHONPATH=python .venv/bin/python -m unittest discover -s python/tests`: 33 discovered: 31 passed, 2 processed/raw PBMC tests skipped because their separate files were not supplied.
- `git diff --check`: passed.

## Remaining scope

The initial outcome is one exact count-expression feature with log1p CP10K normalization. Identifier aliases, cross-species conversion, partial feature intersections, multivariate models, confidence intervals and independently reviewed positive public-study pairs remain future work. Identical identifier sets are necessary for this conservative protocol but do not establish comparable assays; measurement review is a separate human attestation. The successful-score path has synthetic software fixtures only.

Original matrices, raw donor and cell vectors stay in the worker. Feature lists, annotation tables and QC selection arrays still occupy Python memory; this increment does not impose a global process memory cap or package the Python runtime for clean-machine installation.

## Two independent public distributions — 2026-12-01

The second input is the 20,000-cell Heart Cell Atlas H5AD distributed by scvi-tools. The checks use the downloaded file before optional cell-type filtering. These inputs exercise cross-study abstention because both contain `ISG15` but have different feature sets. [Heart Cell Atlas publication](https://pubmed.ncbi.nlm.nih.gov/32971526/) · [Kang publication](https://pubmed.ncbi.nlm.nih.gov/29227470/) · [Files, checksums and reproduction steps](QUICKSTART.md#two-study-donor-evaluation)

| Input | Default QC retained | Donor column | Retained donors | Features in X |
| --- | ---: | --- | ---: | ---: |
| Kang 2018 | 24,562 / 24,673 | `replicate` | 8 | 15,706 |
| Heart Cell Atlas 20k | 20,000 / 20,000 | `donor` | 14 | 26,662 |

With the staged Apple-silicon Python 3.12.16 worker, both public Rust integrations passed. An independent AnnData calculation matched the complete default QC masks, all 22 donor cell counts, and each donor's ISG15 mean within absolute tolerance `1e-10`. M0 saved `feature_space_mismatch`, `measurement_unreviewed` and `insufficient_donors` among its reasons, with null prediction and MAE. The last reason refers to reviewed train/test identities. After package restore, SQLite reopen and SHA-256 reconnection of both original files, reinspection reproduced the same worker result and the fresh baseline saved the same reasons. Both original digests matched.

Heart uses AnnData dataframe 0.1 object references from integer code arrays to their category dictionaries. QC saves the published donor labels, and exports rebind the dictionaries in the destination H5AD. With a minimum of 600 detected genes, the Heart export contained 16,229 cells from 14 donors. Original observation values, feature annotations, selected expression values and the source file digest matched. Historical archives containing integer codes in place of these donor labels require a fresh QC run for inspection or retained-cell export. The original QC archive is preserved.

The Python worker reports successful QC as `ready`. Rust translates this to the portable cohort status `complete` during capture and archive verification. Kang's partial QC is retained separately. A disconnected source contributes its own integrity error. A feature-space or matrix mismatch requires an observed difference between inputs.

The preflight retains its 15-second integrity deadline. On this development Mac under variable load, a standalone sequential SHA-256 read of the two originals took 4.92 s and 8.32 s with the debug hash dependency. Optimizing that dependency in the development profile yielded 0.30 s and 0.48 s with identical digests. These timings describe that pair of runs.

Run the optional retained-export comparison from the repository root after setting the Heart path in the recipe.

```sh
PYTHONPATH=python:python/tests .venv/bin/python -m unittest \
  test_stream_export.StreamExportTests.test_public_heart_dataframe_references_and_retained_export
```

## Evaluation history integrity

Reviewed on 2026-12-12. The desktop preflight now flags every source where the same active, reviewed common donor would supply multiple means within the training controls or within the test set. A separate overlap check includes non-control training arms. Excluded cohorts and labels with zero retained cells contribute no means.

Rust replays each decision from the preceding inspections and the historical preflight. An inspection saved later cannot justify an earlier score or replace the explanation for an earlier abstention. Scored records also have their study design checked against frozen metadata and donor mappings. A later change to the live registry leaves those records intact. New executions still require a fresh source and QC check.

| Check | Verification |
| --- | --- |
| Fractional values | A synthetic sequence of 16 four-donor scenarios reproduced rejection of a valid score after ordinary JSON decoding. Reading the original numeric tokens for the donor means, control mean and MAE restored exact equality in every scenario. The JSON schema and the QC manifest reader stay unchanged. |
| Invalid history | Changed reasons, references to future inspections, missing preflight, inconsistent donor counts and an overlapping study with recalculated context hashes were rejected. Failed restores left the active revision unchanged. |
| Public H5AD | The bundled worker passed the Kang, Kang/Heart, two-arm PBMC and four-arm PBMC integration tests. The two-study check reproduced the eight Kang and fourteen Heart donor summaries after restore and reconnection, with the same abstention reasons. |
| Older packages | Seven existing public-data packages reopened in separate temporary SQLite stores with identical evaluation histories and unchanged package SHA-256. Two contained PBMC observations and abstentions. Five contained other QC and annotation workflows. |
| Editor | A Chromium test with simulated Tauri replies exercised Japanese and Simplified Chinese at 720 × 900 and English at 1360 × 900. After a revision change or evidence edit, the old confirmation cleared. A new confirmation and save used the updated revision. No page errors or console warnings were observed. This check covers the React controls. The Rust integrations exercise persistence separately. |

The historical package test accepts an OS path list of local copies. It extracts each package into a temporary directory and checks the input digest again after reopening. On macOS, two examples from the [PBMC recipes](PBMC_STUDY_PAIR.md) can be checked with the following command.

```sh
export CAUSALMED_TEST_PACKAGES="/path/to/PBMC-study-review.causalmed:/path/to/PBMC-paired-controls.causalmed"
cargo test --locked -p causalmed --lib historical_packages_preserve_evaluation_audits_on_reopen -- --ignored --nocapture
```

The saved preflight describes the original run. Replay checks internal consistency and cannot establish who reviewed the inputs or whether a disconnected file still exists. The scored path remains verified on synthetic data only.
