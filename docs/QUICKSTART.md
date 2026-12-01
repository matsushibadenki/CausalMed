# First H5AD workflow

[English](#english) · [日本語](#日本語) · [简体中文](#简体中文)

## English

1. Launch the native app using the [development setup](../README.md#development-setup). In **Datasets**, import a local H5AD file and check the dimensions and fields.
2. Identify the column that records biological donors. Run expression QC with that column and review retained and excluded counts. Export retained cells to a new H5AD, or export the complete QC decisions as ZIP.
3. To evaluate a real scalar outcome, register the sources, record the study and annotation roles, capture the QC donor census and review donor identity and measurement comparability. Use **Check eligibility**, then open **Benchmark → Real H5AD · scalar outcome** and inspect an exact gene ID. **Run guarded M0** saves explicit reasons and withholds scores when checks fail. [Protocol and limits](../README.md#real-h5ad-scalar-outcomes-and-guarded-m0)
4. Save the project. After reopening its package, reconnect the original H5AD by SHA-256 and run eligibility again. Use the saved QC history to reproduce a retained-cell export.

The public-data tests below exercise software behavior. Running them does not establish biological validity or model performance.

## 日本語

1. [開発手順](../README.md#development-setup)でネイティブアプリを起動します。データセット画面でローカルのH5ADを取り込み、行列の大きさと注釈を確認します。
2. 生物学的なドナーを示す列を指定して発現QCを実行します。保持・除外件数を確認し、保持細胞は新しいH5ADに、全QC判定はZIPに書き出せます。
3. 実データで単一遺伝子の評価を行うには、原本、研究、注釈列の役割を登録し、QCのドナー集計を取り込みます。ドナーの対応と測定の比較可能性を確認したうえで、適格性を確認し、ベンチマークの実H5AD評価で遺伝子IDを指定します。条件を満たさない場合、M0は理由を保存してスコアの算出を保留します。 [評価手順と制約](../README.md#real-h5ad-scalar-outcomes-and-guarded-m0)
4. プロジェクトを保存します。復元後はSHA-256で原本を再接続し、適格性を再確認します。保存したQC履歴から同じ保持細胞を書き出せます。

下記の公開データテストではソフトウェアの動作を確認します。生物学的妥当性とモデル性能の検証は別途必要です。

## 简体中文

1. 按照[开发步骤](../README.md#development-setup)启动原生应用。在数据集界面导入本地 H5AD，检查矩阵维度和注释。
2. 指定记录生物学供体的列并运行表达量质控。查看保留与排除的细胞数。可将保留细胞导出为新的 H5AD，也可将完整质控判定导出为 ZIP。
3. 若要评估真实数据中的单基因指标，请登记数据源、研究和注释列的用途，记录质控后的供体统计，并审核供体身份与测量可比性。检查资格后，在真实 H5AD 基准评估中指定准确的基因 ID。条件未满足时，M0 会保存原因并暂缓评分。 [评估流程与限制](../README.md#real-h5ad-scalar-outcomes-and-guarded-m0)
4. 保存项目。恢复后，通过 SHA-256 重新关联原始 H5AD 并重新检查资格。可从已保存的质控历史重新导出保留细胞。

下方的公开数据测试用于验证软件行为。生物学有效性与模型性能需要独立验证。

## Public-data checks

Use a local copy of the public Kang 2018 fixture linked in the [validation notes](REAL_OUTCOME_VALIDATION.md#public-input-and-reference-calculation) and a Python runtime prepared by the [development setup](../README.md#development-setup). The fixture's expected SHA-256 is `e6a5adac64dcdeb36eaba27db49b63e0c64bb0ed4a64c6705971506b41c39830`. Compare the digest before running the checks.

```sh
export CAUSALMED_TEST_DONOR_H5AD=/absolute/path/to/kang2018.h5ad
shasum -a 256 "$CAUSALMED_TEST_DONOR_H5AD"
cargo test --locked -p causalmed --lib real_project_restore_relink_and_historical_export -- --ignored
cargo test --locked -p causalmed --lib public_scalar_outcome_restore_relink_abstention_and_project_isolation -- --ignored
```

The project check covers QC history, package restore, source relinking and historical export. The scalar outcome check covers donor aggregation, provenance, abstention and project isolation. Use the [validation notes](REAL_OUTCOME_VALIDATION.md) to interpret the results.

## Two-study donor evaluation

| Public distribution | QC donor column | Matrix and feature | Expected file SHA-256 |
| --- | --- | --- | --- |
| [Kang 2018, Pertpy H5AD](https://exampledata.scverse.org/pertpy/kang_2018.h5ad) | `replicate` | `X`, `_index`, `ISG15` | `e6a5adac64dcdeb36eaba27db49b63e0c64bb0ed4a64c6705971506b41c39830` |
| [Heart Cell Atlas, scvi-tools 20k H5AD](https://raw.githubusercontent.com/YosefLab/scVI-data/master/hca_subsampled_20k.h5ad) | `donor` | `X`, `_index`, `ISG15` | `4a54acfa72faf108473f8c2705894eea2194b45a2b5e21b7630bdd32eaf1e808` |

**English.** Download the original H5AD files above. For each, run QC with the indicated donor column and default thresholds, register it and capture its QC donor census in the same project. New registrations of these exact files prefill the citation, source and observed column roles. Leave the review boxes unchecked for this exercise. Save the indicated feature plan, inspect expression, check eligibility and run guarded M0. Each study yields donor observations. Their feature sets differ and assay comparability needs independent review, so the saved baseline withholds the score. The Heart input is the full 20,000-row file before the optional scvi-tools cell-type filter. [Distribution and preprocessing](https://docs.scvi-tools.org/en/1.5.1/api/reference/scvi.data.heart_cell_atlas_subsampled.html)

**日本語。** 表の原本ごとにドナー列を指定して既定値でQCを実行し、同じプロジェクトで登録とドナー集計の取り込みを行います。この検証ではレビュー欄を未確認のままにします。`ISG15` の発現を調べ、適格性を確認してM0を実行します。各研究のドナー平均を確認でき、遺伝子集合の不一致と測定の比較可能性が未確認であることが保留理由として保存されます。

**简体中文。** 分别使用表中的供体列和默认阈值运行质控，将两个数据源登记到同一项目并记录供体统计。本次验证保留未审核状态。检查 `ISG15` 的表达，核验资格并运行 M0。可以查看各研究的供体均值。两个研究的基因集合不同，测量可比性也有待独立审核，系统会保存暂缓评分的原因。

To reproduce the checks from the repository root with the development worker on macOS, set both paths to the original downloads. The test pins both digests, checks donor counts and means against independent AnnData calculations, saves and restores the project, and reconnects both originals before repeating the inspection.

```sh
export CAUSALMED_TEST_DONOR_H5AD=/absolute/path/to/kang_2018.h5ad
export CAUSALMED_TEST_HEART_H5AD=/absolute/path/to/hca_subsampled_20k.h5ad
CAUSALMED_PYTHON="$PWD/.venv/bin/python" TAURI_CONFIG='{"bundle":{"active":false,"resources":[]}}' \
  cargo test --locked -p causalmed --lib public_two_study_donor_observations_and_restored_abstention -- --ignored --nocapture
```

For two PBMC cohorts with identical feature sets and a portable project ready for scientific review, see the [four-donor GEO recipe](PBMC_STUDY_PAIR.md).
