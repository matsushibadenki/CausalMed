# Reviewing 24-hour STAMP PBMC samples

The public STAMP CosMx deposit contains four 24-hour PBMC samples with a 1,000-target RNA panel. The preparation recipe produces one H5AD per GEO accession. Each file keeps the deposited count matrix, cell barcodes, feature order, sample name, field of view, replicate label and layout-cluster assignment. The application can show the distribution of those assignments across retained cells with the donor field left empty. [GEO series GSE290466](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE290466) · [Study, Figure 4E](https://pmc.ncbi.nlm.nih.gov/articles/PMC12551790/)

| Accession | Deposited sample | Input cells | Retained cells | Distinct retained cluster labels |
| --- | --- | ---: | ---: | ---: |
| GSM8814956 | aCD3aCD28_24h_r1 | 48,665 | 22,056 | 23 |
| GSM8814957 | aCD3aCD28_24h_r2 | 48,192 | 21,971 | 25 |
| GSM8814960 | ctrl_24h_r1 | 55,367 | 26,123 | 25 |
| GSM8814961 | ctrl_24h_r2 | 53,715 | 26,395 | 27 |

These counts use the app's default QC thresholds as a software check on a targeted panel. The feature index has no symbols with the default mitochondrial prefix `MT-`, so the mitochondrial fraction is unavailable. Each of the 96,545 retained cells has a deposited cluster label. The recipe checks all 16 source file digests, joins QS annotations to matrix columns by unique barcode within each accession, and verifies total counts and detected features per cell.

## What the labels establish

All four deposited QS objects contain 112 cell metadata fields. The recipe records their names, the source SHA-256 digests and the original cluster key in `uns/stamp_preparation`. The deposit script extracts samples from `layout_sce.qs`. The authors' downstream analysis assigns final cell types using another clustering result. Transferring the published letter-to-type mapping to the deposited cluster letters would require a verified cell-level join. The donor identity behind each replicate is also unverified. Retain the original label spelling, use the sample as the counting unit, and leave donor and biological cell-type mappings empty for this review. [GEO preparation](https://github.com/Single-Cell-Genomics-Group-CNAG-CRG/STAMP/blob/806dc0a42543e636d3530fb5adba430a287c389d/data/scripts_GEO/OrganizeDataMultiSample.R) · [Sample layout](https://github.com/Single-Cell-Genomics-Group-CNAG-CRG/STAMP/blob/806dc0a42543e636d3530fb5adba430a287c389d/scripts/stamp_13a/Preparation/AddLayout.R) · [Author annotation analysis](https://github.com/Single-Cell-Genomics-Group-CNAG-CRG/STAMP/blob/806dc0a42543e636d3530fb5adba430a287c389d/scripts/stamp_13a/Lvl1/Lvl1.qmd)

## Open the saved results

Restore `STAMP-24h.causalmed`. Under **Datasets → QC history**, select two different accessions and choose **Compare**. Each chart uses all QC-retained cells in its own file as its denominator. Expand **Remaining labels** for the complete inventory. These summaries are available before relinking. Relink the matching H5AD by checksum to export the retained cells of a historical result.

**日本語**　「データセット → QC履歴」で2試料を選び、「比較」を押します。「残りのラベル」を開くとすべてのクラスタが表示されます。割合の分母は各試料の保持細胞数です。

**简体中文**　在“数据集 → 质控历史”中选择两个样本，点击“比较”。展开“其余标签”可查看全部聚类。各样本的占比以本样本的保留细胞总数为分母。

## Reproduce

Run from the repository root using the development Python environment. Input preparation also requires R with `qs` (verified with 0.27.3). The app reads the resulting H5AD files with its usual Python worker. Use a new output directory for preparation.

```sh
inputs="$PWD/.worker-cache/test-data/stamp-deposit"
samples="$PWD/.worker-cache/test-data/stamp-24h"
mkdir -p "$inputs"
.venv/bin/python scripts/public_data/prepare_stamp_pbmc.py --urls |
  while IFS= read -r url; do
    curl --fail --location --retry 3 "$url" --output "$inputs/${url##*/}" || exit 1
  done
.venv/bin/python scripts/public_data/prepare_stamp_pbmc.py \
  --source "$inputs" --output "$samples" --rscript Rscript
CAUSALMED_STAMP_SAMPLES="$samples" \
CAUSALMED_STAMP_PACKAGE="$samples/STAMP-24h.causalmed" \
  cargo test -p causalmed public_stamp_sample_composition_roundtrip -- --ignored --nocapture
```

The integration check runs the Rust-supervised worker for each input, restores the portable project, and compares the persisted sample summaries against their original manifests before reconnecting sources. It then verifies each historical export against an independent SciPy/AnnData calculation, including retained barcodes in source order, expression values, annotations, features and input digests. The SHA-256 of each source H5AD is checked again after export.
