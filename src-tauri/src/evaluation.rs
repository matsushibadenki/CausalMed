use crate::h5ad::Worker;
use causalmed_core::{
    evaluation::{self, EvaluationContext},
    Document,
};
use serde_json::{json, Value};
pub fn jobs(doc: &Document, worker: &Worker) -> Result<(EvaluationContext, Value), String> {
    let ctx = evaluation::context(doc).map_err(|e| e.to_string())?;
    if ctx.inputs.is_empty() {
        return Err("evaluation_no_cohorts".into());
    }
    let jobs: Vec<_> = ctx
        .inputs
        .iter()
        .map(|i| {
            let o = &i.cohort.observation;
            // A trashed QC run cannot be used even if an old inspection is saved.
            if worker.history_record(&o.qc_id).is_err() {
                return json!({"issue":"selection_changed"});
            }
            match worker.export_source(&o.qc_id) {
                Ok(s)
                    if s.source.is_file() && s.selection["manifestSha256"] == o.manifest_sha256 =>
                {
                    json!({"path":s.source,"selectionDir":s.directory,"selection":s.selection})
                }
                _ => json!({"issue":"file_changed"}),
            }
        })
        .collect();
    Ok((ctx, json!(jobs)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{cohorts, datasets, h5ad, project};
    use causalmed_core::{
        evaluation::{OutcomeResult, OutcomeSpec},
        ResearchStore,
    };
    use std::fs;
    fn compare_reference(
        source: &std::path::Path,
        directory: &std::path::Path,
        donor_column: &str,
        feature_id: &str,
        symbol_column: &str,
        row: &evaluation::SourceOutcome,
    ) {
        // Test-only independent calculation from the original matrix and saved QC mask.
        let script = r#"
import anndata as ad, numpy as np, json, sys
data = ad.read_h5ad(sys.argv[1])
with np.load(sys.argv[2], allow_pickle=False) as qc:
    keep = qc['retained']
gene = data.var_names.get_loc(sys.argv[4])
totals = np.asarray(data.X.sum(axis=1, dtype=np.float64)).ravel()
genes = np.asarray((data.X > 0).sum(axis=1)).ravel()
expected = (totals > 0) & (genes >= 200) & (genes <= 6000)
symbols = data.var_names if sys.argv[5] == '_index' else data.var[sys.argv[5]]
mito = np.asarray(symbols.str.upper().str.startswith('MT-'))
if mito.any():
    mt_counts = np.asarray(data.X[:, mito].sum(axis=1, dtype=np.float64)).ravel()
    expected &= mt_counts * 100 <= totals * 20
np.testing.assert_array_equal(keep, expected)
counts = data.X[:, gene].toarray().ravel()[keep].astype(np.float64)
library = totals[keep]
values = np.log1p(counts / library * 10000)
donors = data.obs[sys.argv[3]].astype(str).to_numpy()[keep]
print(json.dumps({d: [int((donors == d).sum()), values[donors == d].mean()] for d in np.unique(donors)}))
"#;
        let output = std::process::Command::new(h5ad::python_path())
            .args(["-c", script])
            .arg(source)
            .arg(directory.join("cells.npz"))
            .arg(donor_column)
            .arg(feature_id)
            .arg(symbol_column)
            .output()
            .unwrap();
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        let reference: std::collections::BTreeMap<String, (u64, f64)> =
            serde_json::from_slice(&output.stdout).unwrap();
        assert_eq!(reference.len(), row.donors.len());
        for donor in &row.donors {
            let (cells, mean) = reference[&donor.label];
            assert_eq!(donor.cells, cells);
            assert!((donor.mean - mean).abs() < 1e-10);
        }
    }

    mod pbmc_pair;

    #[test]
    #[ignore = "requires checksum-pinned public Kang and Heart Cell Atlas H5ADs and anndata"]
    fn public_two_study_donor_observations_and_restored_abstention() {
        let root = tempfile::tempdir().unwrap();
        let project = project::create(root.path(), "Two public studies", 0).unwrap();
        let worker = Worker::new(project.path());
        let scope = worker.snapshot().project_key;
        let mut store = ResearchStore::open(project.path().join("research.sqlite3")).unwrap();
        let files = [
            (
                "CAUSALMED_TEST_DONOR_H5AD",
                "e6a5adac64dcdeb36eaba27db49b63e0c64bb0ed4a64c6705971506b41c39830",
                "replicate",
                8,
            ),
            (
                "CAUSALMED_TEST_HEART_H5AD",
                "4a54acfa72faf108473f8c2705894eea2194b45a2b5e21b7630bdd32eaf1e808",
                "donor",
                14,
            ),
        ];
        for (env, sha, column, _) in files {
            let path = std::path::PathBuf::from(std::env::var(env).unwrap());
            worker.reserve(120).unwrap();
            worker.run_analysis(
                &h5ad::python_path(),
                h5ad::worker_script(),
                &path,
                &json!({"donorColumn":column}),
                sha,
            );
            assert_eq!(
                worker.snapshot().status,
                "completed",
                "{:?}",
                worker.snapshot().error
            );
            let doc = datasets::register(&mut store, &worker, &scope, sha).unwrap();
            let meta = &doc
                .datasets
                .iter()
                .find(|r| r.observation.sha256 == sha)
                .unwrap()
                .metadata;
            assert_eq!(meta.donor_column, column);
            assert!(!meta.reviewed);
            cohorts::capture(&mut store, &worker, &scope, sha, doc.revision).unwrap();
        }
        store
            .set_evaluation_plan(
                OutcomeSpec {
                    feature_id: "ISG15".into(),
                    feature_column: "_index".into(),
                },
                String::new(),
                false,
                store.snapshot().revision,
            )
            .unwrap();
        let (ctx, inputs) = jobs(&store.snapshot(), &worker).unwrap();
        worker.reserve(120).unwrap();
        worker.run_outcome(ctx.clone(), inputs);
        let state = worker.snapshot();
        assert_eq!(state.status, "completed", "{:?}", state.error);
        let result: OutcomeResult = serde_json::from_value(state.outcome_report.unwrap()).unwrap();
        assert_eq!(result.inputs.len(), 2);
        for (_, sha, column, count) in files {
            let row = result
                .inputs
                .iter()
                .find(|r| r.source_sha256 == sha)
                .unwrap();
            assert!(row.issues.is_empty(), "{:?}", row.issues);
            assert_eq!(row.donors.len(), count);
            let src = worker.export_source(&row.qc_id).unwrap();
            compare_reference(&src.source, &src.directory, column, "ISG15", "_index", row);
            eprintln!(
                "{} retained={} donors={} genes={}",
                column, row.retained, count, row.feature_count
            );
        }
        store.record_outcome(ctx, result).unwrap();
        let eligibility = cohorts::assess(&store.snapshot(), &worker, &scope).unwrap();
        for check in &eligibility.cohorts {
            assert_eq!(
                check.issues.iter().any(|s| s == "qc_partial"),
                check.source_sha256 == files[0].1
            );
            assert!(!check
                .issues
                .iter()
                .any(|s| s == "qc_unavailable" || s == "source_unverified"));
        }
        let doc = store.run_real_baseline(eligibility).unwrap();
        let stage = project::stage_save(project.path(), &doc, &worker).unwrap();
        let package = root.path().join("public-studies.causalmed");
        project::save(stage.path(), &package).unwrap();
        let unpacked = project::unpack(&package, root.path()).unwrap();
        let portable = project::validate(unpacked.path()).unwrap();
        let db = unpacked.path().join("research.sqlite3");
        ResearchStore::open(&db)
            .unwrap()
            .restore_document(portable, doc.revision)
            .unwrap();
        let mut reopened = ResearchStore::open(db).unwrap();
        let restored = reopened.snapshot();
        fs::copy(
            unpacked.path().join("selected.json"),
            unpacked.path().join("h5ad-metadata.json"),
        )
        .unwrap();
        let baseline = restored.evaluations.last().unwrap();
        assert!(baseline.abstained && baseline.control_mean.is_none() && baseline.mae.is_none());
        for expected in [
            "feature_space_mismatch",
            "measurement_unreviewed",
            "insufficient_donors",
        ] {
            assert!(baseline
                .reasons
                .iter()
                .any(|reason| reason.code == expected));
        }
        assert_eq!(
            json!(baseline.reasons),
            json!(doc.evaluations.last().unwrap().reasons)
        );
        assert_eq!(
            restored.evaluations[0]
                .outcome
                .as_ref()
                .unwrap()
                .inputs
                .len(),
            2
        );
        let rw = Worker::new(unpacked.path());
        let (_, disconnected) = jobs(&restored, &rw).unwrap();
        assert!(disconnected
            .as_array()
            .unwrap()
            .iter()
            .all(|job| job["issue"] == "file_changed"));
        for (env, sha, _, _) in files {
            let path = std::path::PathBuf::from(std::env::var(env).unwrap());
            let cohort = restored
                .cohorts
                .iter()
                .find(|c| c.observation.source_sha256 == sha)
                .unwrap();
            rw.select_history(&cohort.observation.qc_id).unwrap();
            rw.reserve(120).unwrap();
            rw.run_relink(&h5ad::python_path(), h5ad::worker_script(), &path, sha);
            assert_eq!(
                rw.snapshot().status,
                "completed",
                "{:?}",
                rw.snapshot().error
            );
            assert_eq!(project::digest(&path).unwrap(), sha);
        }
        let (ctx, inputs) = jobs(&restored, &rw).unwrap();
        rw.reserve(120).unwrap();
        rw.run_outcome(ctx.clone(), inputs);
        let restored_state = rw.snapshot();
        assert_eq!(restored_state.status, "completed");
        let again = restored_state.outcome_report.unwrap();
        let original = doc.evaluations[0].outcome.as_ref().unwrap();
        assert_eq!(again, json!(original));
        reopened
            .record_outcome(ctx, serde_json::from_value(again).unwrap())
            .unwrap();
        let eligibility =
            cohorts::assess(&reopened.snapshot(), &rw, &rw.snapshot().project_key).unwrap();
        let repeated = reopened.run_real_baseline(eligibility).unwrap();
        let decision = repeated.evaluations.last().unwrap();
        assert!(decision.abstained && decision.mae.is_none() && decision.control_mean.is_none());
        assert_eq!(json!(decision.reasons), json!(baseline.reasons));
    }

    #[test]
    #[ignore = "requires CAUSALMED_TEST_DONOR_H5AD and anndata"]
    fn public_scalar_outcome_restore_relink_abstention_and_project_isolation() {
        let root = tempfile::tempdir().unwrap();
        let a = project::create(root.path(), "Real outcome A QA", 0).unwrap();
        let b = project::create(root.path(), "Real outcome B QA", 0).unwrap();
        let source = root.path().join("kang.h5ad");
        fs::copy(std::env::var("CAUSALMED_TEST_DONOR_H5AD").unwrap(), &source).unwrap();
        let sha = project::digest(&source).unwrap();
        let w = Worker::new(a.path());
        let scope = w.snapshot().project_key;
        let mut s = ResearchStore::open(a.path().join("research.sqlite3")).unwrap();
        w.reserve(120).unwrap();
        w.run_analysis(
            &h5ad::python_path(),
            h5ad::worker_script(),
            &source,
            &json!({"donorColumn":"replicate"}),
            "",
        );
        assert_eq!(w.snapshot().status, "completed");
        let original_report = w.snapshot().report;
        let d = datasets::register(&mut s, &w, &scope, &sha).unwrap();
        let mut m = d.datasets[0].metadata.clone();
        m.donor_column = "replicate".into();
        m.condition_column = "cell_type".into();
        m.perturbation_column = "label".into();
        let d = s.update_dataset(&sha, m, d.revision).unwrap();
        let d = cohorts::capture(&mut s, &w, &scope, &sha, d.revision).unwrap();
        s.set_evaluation_plan(
            OutcomeSpec {
                feature_id: "ISG15".into(),
                feature_column: "_index".into(),
            },
            "".into(),
            false,
            d.revision,
        )
        .unwrap();
        let (ctx, input) = jobs(&s.snapshot(), &w).unwrap();
        w.reserve(120).unwrap();
        w.run_outcome(ctx.clone(), input);
        assert_eq!(w.snapshot().status, "completed", "{:?}", w.snapshot().error);
        assert_eq!(w.snapshot().operation, "inspect_outcome");
        assert_eq!(w.snapshot().report, original_report);
        let out: OutcomeResult =
            serde_json::from_value(w.snapshot().outcome_report.unwrap()).unwrap();
        assert_eq!(out.inputs[0].donors.len(), 8);
        assert!(out.inputs[0].issues.is_empty());
        // Independent full-matrix reference is confined to this test process.
        let selection = w
            .export_source(&ctx.inputs[0].cohort.observation.qc_id)
            .unwrap();
        compare_reference(
            &source,
            &selection.directory,
            "replicate",
            "ISG15",
            "_index",
            &out.inputs[0],
        );
        eprintln!(
            "public ISG15 retained={} donors={:?}",
            out.inputs[0].retained,
            out.inputs[0]
                .donors
                .iter()
                .map(|d| (&d.label, d.mean))
                .collect::<Vec<_>>()
        );
        s.record_outcome(ctx, out).unwrap();
        let eligibility = cohorts::assess(&s.snapshot(), &w, &scope).unwrap();
        let doc = s.run_real_baseline(eligibility).unwrap();
        let baseline = doc.evaluations.last().unwrap();
        assert!(baseline.abstained);
        assert!(baseline.mae.is_none());
        assert!(baseline
            .reasons
            .iter()
            .any(|r| r.code == "measurement_unreviewed"));
        assert!(baseline.reasons.iter().any(|r| r.code == "qc_partial"));
        // A saved inspection cannot bypass a subsequently trashed QC run.
        let qid = &doc.cohorts[0].observation.qc_id;
        crate::trash::history(&w, &scope, qid, false).unwrap();
        let blocked = cohorts::assess(&s.snapshot(), &w, &scope).unwrap();
        assert!(blocked.cohorts[0].issues.contains(&"qc_unavailable".into()));
        let doc = s.run_real_baseline(blocked).unwrap();
        assert!(doc.evaluations.last().unwrap().mae.is_none());
        crate::trash::history(&w, &scope, qid, true).unwrap();
        let stage = project::stage_save(a.path(), &doc, &w).unwrap();
        let package = root.path().join("scalar.causalmed");
        project::save(stage.path(), &package).unwrap();
        let unpacked = project::unpack(&package, root.path()).unwrap();
        let restored = project::validate(unpacked.path()).unwrap();
        assert_eq!(restored.evaluations.len(), 3);
        fs::copy(
            unpacked.path().join("selected.json"),
            unpacked.path().join("h5ad-metadata.json"),
        )
        .unwrap();
        let rw = Worker::new(unpacked.path());
        let (_, missing) = jobs(&restored, &rw).unwrap();
        assert_eq!(missing[0]["issue"], "file_changed");
        let moved = root.path().join("moved.h5ad");
        fs::rename(&source, &moved).unwrap();
        rw.reserve(120).unwrap();
        rw.run_relink(&h5ad::python_path(), h5ad::worker_script(), &moved, &sha);
        assert_eq!(rw.snapshot().status, "completed");
        let (ctx, input) = jobs(&restored, &rw).unwrap();
        rw.reserve(120).unwrap();
        rw.run_outcome(ctx, input);
        assert_eq!(rw.snapshot().status, "completed");
        assert_eq!(
            rw.snapshot().outcome_report.unwrap()["inputs"][0]["donors"]
                .as_array()
                .unwrap()
                .len(),
            8
        );
        let bs = ResearchStore::open(b.path().join("research.sqlite3")).unwrap();
        assert!(bs.snapshot().evaluations.is_empty());
        assert!(jobs(&bs.snapshot(), &Worker::new(b.path())).is_err());
        assert_eq!(project::digest(&moved).unwrap(), sha);
    }
}
