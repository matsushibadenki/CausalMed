# Public PBMC study-pair review

The CausalMed scalar outcome worker inspected four public human PBMC libraries from two studies. All four deposited count matrices have the same 36,601 unique gene IDs, symbols, feature types and order. ISG15 has the exact ID `ENSG00000187608`. The comparison is suitable for checking feature alignment, donor aggregation and abstention. Study, stimulus, culture schedule and reported donor sex co-vary across these two arms.

## Source selection

| Draft role | Study and material | Original donor → GEO library | Measurement context |
| --- | --- | --- | --- |
| Training comparator | GSE303537, pre-CBD P2, condition 1 | H002 → GSM9129490, H005 → GSM9129496 | PBMC, no CD3/CD28, CBD or tacrolimus in the selected condition. The study describes a 72-hour ex vivo preparation. Cell Ranger 7.1.0, GRCh38-2020-A. |
| Held-out observation | GSE226572, healthy-donor arm | D34 → GSM7079700, D38 → GSM7079708 | PBMC, 24 hours of IFN-β exposure within 36 hours of culture. Cell Ranger 6.0, GRCh38 release 98. |

The two selected training records report female participants. The second study reports recruitment of young male donors for this arm. The selected GSMs correspond to distinct donor labels within each study. The draft mappings include sample-specific GEO links and remain available for review. Other visits, time points and technical replicates are excluded from this recipe. [Training study](https://pubmed.ncbi.nlm.nih.gov/41252210/) · [H002](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM9129490) · [H005](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM9129496) · [Held-out study](https://pubmed.ncbi.nlm.nih.gov/38118407/) · [D34](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM7079700) · [D38](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM7079708)

## Observations and open questions

| Study | Barcodes with ≥750 detected genes | Cells retained by app QC | Retained cells by original donor |
| --- | ---: | ---: | --- |
| GSE303537 | 19,199 | 19,073 | H002 9,044 · H005 10,029 |
| GSE226572 | 13,205 | 12,719 | D34 8,415 · D38 4,304 |

Preparation applies the same ≥750 detected-gene barcode filter to each deposited matrix before writing the two H5ADs. This is a recipe-specific selection of candidate cells. The original studies used additional QC and downstream exclusions. The adapter keeps every feature and the original integer counts for each selected row. Each output row records the input accession, zero-based row in the barcode list, barcode and donor. The H5AD stores original URLs, file digests, input barcode counts and the selection rule in `uns/geo_preparation`.

In the app, use expression matrix `X`, feature symbols from `name`, donor column `donor` and the default expression thresholds. Register each file and assign `condition` and `perturbation` to the corresponding roles. For expression inspection, use the **variable index** and exact Ensembl ID above. An independent check matched the entire QC mask and donor means within an absolute tolerance of `1e-10`. A separate raw-input check compared every retained preparation barcode, source row, feature ID, symbol and sparse count to the original GEO files.

The held-out perturbation appears only in the second study. Differences in culture schedule, donor composition, cell recovery and processing could influence a cross-study contrast. Whole-PBMC averages also depend on cell-type composition. The saved evaluation retains its review reasons and null metrics. Researchers reviewing this pair should record whether donor identity and assay/context comparability are sufficiently supported for their intended comparison. A study design with comparable culture controls and treatment arms across studies would help distinguish study effects from the perturbation.

The integration check restored the portable project in a fresh directory and reconnected both H5ADs by SHA-256. The second inspection reproduced the full saved outcome, including the feature-space fingerprint, retained cell counts and each donor’s measured value. The project records four proposed donor mappings with sample-level GEO links. They await independent review.

## Reproduce the review

From the repo root on macOS, use the [development setup](../README.md#development-setup). Place the original inputs and generated data in a local directory with several GiB free. The independent reference reads one complete deposited library at a time.

```sh
export CAUSALMED_TEST_PBMC_INPUTS="$PWD/.worker-cache/test-data/pbmc-study-pair"
export CAUSALMED_TEST_PBMC_PAIR="$PWD/.worker-cache/test-data/pbmc-geo-v1"
mkdir -p "$CAUSALMED_TEST_PBMC_INPUTS"
.venv/bin/python scripts/public_data/prepare_pbmc_pair.py --urls |
  while IFS= read -r url; do
    curl --fail --location --retry 2 --output "$CAUSALMED_TEST_PBMC_INPUTS/${url##*/}" "$url" || exit 1
  done
.venv/bin/python scripts/public_data/prepare_pbmc_pair.py \
  --source "$CAUSALMED_TEST_PBMC_INPUTS" --output "$CAUSALMED_TEST_PBMC_PAIR"
PYTHONPATH=python .venv/bin/python -m unittest discover -s python/tests -p test_public_pbmc_pair.py
export CAUSALMED_PBMC_REVIEW_PACKAGE="$CAUSALMED_TEST_PBMC_PAIR/PBMC-study-review.causalmed"
cargo test --locked -p causalmed --lib public_pbmc_pair_exact_features_and_unreviewed_measurements -- --ignored --nocapture
```

The preparation command requires a new output directory and verifies eight pinned source hashes. Two preparations in the same worker environment produced these file digests.

| Prepared H5AD | SHA-256 |
| --- | --- |
| GSE303537.h5ad | `52015c5e3169f93cb855014a1bd3633f2a926efbc0d0086f75135509fb8af7de` |
| GSE226572.h5ad | `df43a361da31c29b0e54fee01a8982e58000029bed92c8a820c516ced5ed97e7` |

For existing prepared files, run the Python and Rust checks directly. Omit `CAUSALMED_PBMC_REVIEW_PACKAGE` to run the Rust check without publishing a local package. With the variable set, use a new package path. Open the package with **Restore project** and reconnect the two generated H5ADs by SHA-256 to repeat inspection.

**日本語**　2研究の4ドナーで全遺伝子IDと元カウントを確認しました。プロジェクト復元後、同じ場所にある2つのH5ADをSHA-256で再接続し、遺伝子ID `ENSG00000187608` のドナー平均を再確認できます。培養時間・ドナー構成・細胞集団の違いをレビューするため、評価スコアは保留されています。

**简体中文**　两个研究的四名供体具有一致的基因集合，已经核对原始计数。恢复项目后，可通过 SHA-256 重新关联同目录下的两个 H5AD，复核基因 `ENSG00000187608` 的供体均值。培养时长、供体构成及细胞群组成仍需审核，因此暂缓评分。

## Within-study donor pairs

The optional four-arm recipe adds the corresponding stimulation arm for H002/H005 and the zero-exposure control for D34/D38. It produces one H5AD per study and arm. The original two-arm recipe is still available. All eight libraries share the complete 36,601-feature table. The same candidate barcode filter selected 64,977 cells and app QC retained 59,836.

| Study | Donor | Control library | Control cells after QC | Comparison library | Comparison cells after QC |
| --- | --- | --- | ---: | --- | ---: |
| GSE303537 | H002 | GSM9129490 | 9,044 | GSM9129491 | 8,647 |
| GSE303537 | H005 | GSM9129496 | 10,029 | GSM9129497 | 8,892 |
| GSE226572 | D34 | GSM7079694 | 6,040 | GSM7079700 | 8,415 |
| GSE226572 | D38 | GSM7079702 | 4,465 | GSM7079708 | 4,304 |

GSE303537 compares the same pre-CBD visit with and without CD3/CD28 stimulation. Both selected conditions omit CBD and tacrolimus. GSE226572 compares zero exposure with 24 hours of IFN-β, with a common 36-hour harvest. The recipe uses the first deposited 0h sample per donor and excludes the additional 0h libraries. Each donor contributes one pair. [GSE303537 sample records](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE303537) · [GSE226572 sample records](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE226572) · [IFN-β study design, Figure 1B](https://pubmed.ncbi.nlm.nih.gov/38118407/)

The package records all four arms with draft donor mappings, accession-level evidence and unassigned model partitions. In **Datasets → Donor alignment & eligibility → Within-study donor pairs**, choose a study and arm combination. Each row shows one explicitly mapped donor, the retained cell count in each arm and whether both identities have been reviewed. The view reads the saved QC census. Eligibility and measurement review remain separate. Different stimuli, harvest schedules, donor populations and unmeasured cell-type proportions limit cross-study comparisons.

Two alternative IFN-β datasets were screened. Kang et al. include paired untreated and stimulated cells from eight lupus donors after six hours. This differs from the selected healthy 24-hour arm. A second study includes a 24-hour assay, but its single-cell RNA measurements come from one donor. Neither resolves the independent, matched cross-study comparison. [Kang et al.](https://pmc.ncbi.nlm.nih.gov/articles/PMC5784859/) · [Single-cell analysis of type I interferons](https://doi.org/10.1038/s44319-026-00750-3)

**日本語**　「データセット」の「研究内のドナーペア」で組み合わせを選ぶと、同じドナーの対照群・比較群の保持細胞数と確認状態が表示されます。研究間で刺激・培養時間・ドナー構成が異なるため、モデル評価は保留です。

**简体中文**　在数据集的“研究内配对供体”中选择研究和组别，即可查看同一供体在两组中的保留细胞数及身份审核状态。两项研究的刺激、培养时长和供体构成不同，模型评分暂缓。

Use the existing raw-input cache or an empty directory. The paired recipe verifies sixteen input digests. Run these commands from the repository root with the development worker.

```sh
export CAUSALMED_TEST_PBMC_INPUTS="$PWD/.worker-cache/test-data/pbmc-study-pair"
export CAUSALMED_TEST_PBMC_ARMS="$PWD/.worker-cache/test-data/pbmc-geo-paired-arms"
mkdir -p "$CAUSALMED_TEST_PBMC_INPUTS"
.venv/bin/python scripts/public_data/prepare_pbmc_pair.py --paired-arms --urls |
  while IFS= read -r url; do
    path="$CAUSALMED_TEST_PBMC_INPUTS/${url##*/}"
    if [ ! -f "$path" ]; then
      curl --fail --location --retry 2 --output "$path.part" "$url" && mv "$path.part" "$path" || exit 1
    fi
  done
.venv/bin/python scripts/public_data/prepare_pbmc_pair.py --paired-arms \
  --source "$CAUSALMED_TEST_PBMC_INPUTS" --output "$CAUSALMED_TEST_PBMC_ARMS"
PYTHONPATH=python .venv/bin/python -m unittest discover -s python/tests -p test_public_pbmc_pair.py
export CAUSALMED_PBMC_ARMS_PACKAGE="$CAUSALMED_TEST_PBMC_ARMS/PBMC-paired-controls.causalmed"
cargo test --locked -p causalmed --lib public_pbmc_within_study_paired_controls -- --ignored --nocapture
```

The [24-hour Lawlor review](LAWLOR_PBMC.md) adds public author cell-type annotations and identifies an independent 24-hour STAMP candidate for composition review.
