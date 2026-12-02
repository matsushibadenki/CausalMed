# Reviewing 24-hour PBMC cell-type annotations

Lawlor et al. deposited RNA counts, cell-type assignments, treatment calls and donor calls for the same run-prefixed barcodes. Ten donors have both a medium-only control and an anti-CD3/CD28 arm harvested at 24 hours. The two H5ADs in this recipe represent two arms of one study. [Study and methods](https://www.frontiersin.org/journals/immunology/articles/10.3389/fimmu.2021.636720/full) · [HCA data deposit](https://explore.data.humancellatlas.org/projects/efea6426-510a-4b60-9a19-277e52bfa815)

| Arm | Donor and treatment singlets | Retained after QC | Assigned cell type | Missing cell type after QC | Coverage |
| --- | ---: | ---: | ---: | ---: | ---: |
| Baseline | 16,175 | 15,076 | 5,207 | 9,869 | 34.5% |
| CD3_CD28 | 21,333 | 20,274 | 5,743 | 14,531 | 28.3% |

The converter joins all 282,528 matrix column names to unique keys in the author CSV. It selects rows with a single, matching treatment call and a Demuxlet singlet call. It preserves the original donor, arm, run, barcode, gene identifiers and zero-based matrix column. The author's `NA` cell type remains missing. The H5AD stores the input digests and selection rule in `uns/lawlor_preparation`. Both arms have 32,738 RNA features. These are Ensembl IDs, so the default symbol-prefix mitochondrial check is unavailable. The table reports default app QC with this limitation.

**Using the project.** Restore the portable project and open **Datasets → QC history**. Pin Baseline and CD3_CD28 and choose **Compare**. Each arm shows how many retained cells with a known donor have an assigned cell type. Expand the donor list to inspect coverage for each person. Choosing a label displays its fraction of that donor's full retained population. The paired-donor view contains ten study-scoped mappings with draft identity status. Historical comparison works before relinking the original H5ADs.

**日本語**　「データセット → QC履歴」で対照群と刺激群を選び、「比較」を押します。各群の注釈率と未割当数、展開すると各ドナーの注釈率を確認できます。ラベル選択後も割合の分母には、そのドナーの未割当の保持細胞を含みます。

**简体中文**　在“数据集 → 质控历史”中选择对照组和刺激组并点击“比较”。每组显示注释率和未分配数，展开后可查看各供体的注释率。选定标签后，分母仍包括该供体所有通过质控但没有细胞类型标签的细胞。

## Independent study candidate

STAMP also profiled human PBMCs after anti-CD3/CD28 exposure and a matched control at 24 hours. The CosMx subseries identifies two stimulated samples (GSM8814956, GSM8814957) and two controls (GSM8814960, GSM8814961). Its sample records identify replicates 1 and 2. A donor identity for each replicate has yet to be verified. Stimulation delivery and readout also differ between studies. STAMP used beads and a targeted 1,000-plex imaging panel. Lawlor used plate-bound antibodies and transcriptome-wide RNA sequencing. These are candidates for reviewing composition across studies. The RNA features and donor evidence do not meet the existing scalar scoring requirements. [STAMP study, Figure 4E](https://pmc.ncbi.nlm.nih.gov/articles/PMC12551790/) · [CosMx series and sample records](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE290466)

The four STAMP accessions now have reproducible sample-level QC results. [STAMP source verification and sample counts](STAMP_PBMC.md)

A second whole-transcriptome study, GSE163014, also reports 24-hour CD3/CD28 stimulation. Its participants were kidney transplant recipients with subclinical rejection on immunosuppression. The clinical trial's control arm continued standard care. Treating that arm designation as an unstimulated healthy-donor control would confound a comparison with Lawlor. This study was excluded from the healthy-PBMC scored evaluation. [Study design](https://www.frontiersin.org/journals/genetics/articles/10.3389/fgene.2020.610682/full) · [GEO series](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE163014)

## Reproduce

From the repository root with the development worker installed, download the two versioned author files. The preparation script verifies both SHA-256 digests before parsing. Allow about 3 GiB of temporary storage on the output volume for the sparse R matrix. The RDS parser is an optional recipe dependency and is independent of the packaged app runtime.

```sh
export CAUSALMED_LAWLOR_INPUTS="$PWD/.worker-cache/test-data/lawlor-pbmc"
export CAUSALMED_LAWLOR_ARMS="$PWD/.worker-cache/test-data/lawlor-24h"
mkdir -p "$CAUSALMED_LAWLOR_INPUTS"
curl --fail --location 'https://service.azul.data.humancellatlas.org/repository/files/347257fa-4174-5741-9a9d-99ef21fa3707?catalog=dcp60&version=2021-02-22T16%3A08%3A23.715288Z' -o "$CAUSALMED_LAWLOR_INPUTS/CZI.PBMC.RNA.matrix.Rds"
curl --fail --location 'https://service.azul.data.humancellatlas.org/repository/files/773e8edd-48af-599a-8726-3f368823dc22?catalog=dcp60&version=2021-02-22T16%3A08%3A23.715288Z' -o "$CAUSALMED_LAWLOR_INPUTS/CZI.PBMC.cell.annotations.csv"
.venv/bin/python -m pip install --no-deps --target .worker-cache/lawlor-rdata rdata==1.0.0 xarray==2025.1.2
export PYTHONPATH="python:$PWD/.worker-cache/lawlor-rdata"
.venv/bin/python scripts/public_data/prepare_lawlor_pbmc.py --source "$CAUSALMED_LAWLOR_INPUTS" --output "$CAUSALMED_LAWLOR_ARMS"
.venv/bin/python -m unittest discover -s python/tests -p test_lawlor_pbmc.py
export CAUSALMED_PYTHON="$PWD/.venv/bin/python"
export CAUSALMED_LAWLOR_PACKAGE="$CAUSALMED_LAWLOR_ARMS/Lawlor-24h.causalmed"
cargo test --locked -p causalmed public_lawlor_annotation_coverage_roundtrip -- --ignored --nocapture
```

Use a new output directory and package path. The Python check compares all selected RNA counts, feature indices, exact barcode annotations, per-donor type counts and missing-label counts with the original files. The desktop integration runs both histories, saves the project, validates the archive, and compares the restored donor rows with those from the first analysis.
