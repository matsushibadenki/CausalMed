use crate::{datasets, h5ad, project};
use causalmed_core::ResearchStore;
use serde_json::json;
use std::path::PathBuf;

#[test]
#[ignore = "requires the four public STAMP H5AD samples"]
fn public_stamp_sample_composition_roundtrip() {
    let samples = PathBuf::from(std::env::var_os("CAUSALMED_STAMP_SAMPLES").unwrap());
    let root = tempfile::tempdir().unwrap();
    let project = project::create(root.path(), "STAMP PBMC · 24 h", 0).unwrap();
    let worker = h5ad::Worker::new(project.path());
    let scope = worker.project_key().unwrap();
    let mut store = ResearchStore::open(project.path().join("research.sqlite3")).unwrap();
    let mut records = Vec::new();
    for (accession, cells) in [
        ("GSM8814956", 48665),
        ("GSM8814960", 55367),
        ("GSM8814957", 48192),
        ("GSM8814961", 53715),
    ] {
        let path = samples.join(format!("{accession}.h5ad"));
        let sha = project::digest(&path).unwrap();
        worker.reserve(300).unwrap();
        worker.run_analysis(
            &h5ad::python_path(),
            h5ad::worker_script(),
            &path,
            &json!({"cellTypeColumn":"deposited_cluster"}),
            &sha,
        );
        let state = worker.snapshot();
        assert_eq!(state.status, "completed", "{:?}", state.error);
        let report = state.report.unwrap();
        assert_eq!(report["cells"], cells);
        let qc = &report["qc"];
        assert_eq!(qc["composition"]["status"], "sample");
        assert_eq!(qc["composition"]["retained"], qc["retained"]);
        assert_eq!(qc["donor"]["column"], "");
        let doc = datasets::register(&mut store, &worker, &scope, &sha).unwrap();
        let mut meta = doc
            .datasets
            .iter()
            .find(|r| r.observation.sha256 == sha)
            .unwrap()
            .metadata
            .clone();
        meta.source_url = format!("https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={accession}");
        meta.source_version = format!("GSE290466 / {accession} / preparation v1");
        meta.notes =
            "24-hour PBMC sample. Deposited layout clusters. Replicate identity unverified.".into();
        meta.condition_column = "condition".into();
        meta.perturbation_column = "perturbation".into();
        store.update_dataset(&sha, meta, doc.revision).unwrap();
        records.push((path, sha, report));
    }
    let doc = store.snapshot();
    let stage = project::stage_save(project.path(), &doc, &worker).unwrap();
    let archive = root.path().join("STAMP-24h.causalmed");
    project::save(stage.path(), &archive).unwrap();
    let unpacked = project::unpack(&archive, root.path()).unwrap();
    let restored = project::validate(unpacked.path()).unwrap();
    assert_eq!(restored.datasets.len(), 4);
    assert!(restored.cohorts.is_empty());
    let history = h5ad::Worker::new(unpacked.path());
    for pair in records.chunks_exact(2) {
        let saved_source = |index: usize| {
            let id = pair[index].2["selection"]["id"].as_str().unwrap();
            history.export_source(id).unwrap()
        };
        let (left, right) = (saved_source(0), saved_source(1));
        history.reserve(120).unwrap();
        history.compare_history(&h5ad::python_path(), h5ad::worker_script(), left, right);
        let comparison = history.snapshot().comparison.unwrap();
        assert_eq!(comparison["comparable"], false);
        assert!(comparison.get("composition").is_none());
        for (side, (_, _, report)) in ["left", "right"].iter().zip(pair) {
            let summary = &comparison["sampleCompositions"][side];
            for key in ["types", "counts", "missing", "retained"] {
                assert_eq!(summary[key], report["qc"]["composition"][key]);
            }
            assert_eq!(
                summary["manifestSha256"],
                report["selection"]["manifestSha256"]
            );
        }
    }
    for (path, sha, report) in &records {
        let id = report["selection"]["id"].as_str().unwrap();
        history.reserve(120).unwrap();
        history.run_relink(
            &h5ad::python_path(),
            h5ad::worker_script(),
            path,
            &history.relink_sha(id).unwrap(),
        );
        assert_eq!(history.snapshot().status, "completed");
        assert_eq!(history.export_source(id).unwrap().source, *path);
        let output = root.path().join(path.file_name().unwrap());
        let source = history.export_source(id).unwrap();
        history.reserve(300).unwrap();
        history.run_export(
            &h5ad::python_path(),
            h5ad::worker_script(),
            source,
            &output,
            "export_h5ad",
        );
        let state = history.snapshot();
        assert_eq!(state.status, "completed", "{:?}", state.error);
        assert_eq!(
            state.last_export.unwrap()["retained"],
            report["qc"]["retained"]
        );
        let reference = root.path().join("report.json");
        std::fs::write(&reference, serde_json::to_vec(report).unwrap()).unwrap();
        let verifier = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../scripts/public_data/verify_stamp_export.py");
        assert!(std::process::Command::new(h5ad::python_path())
            .arg(verifier)
            .arg(path)
            .arg(output)
            .arg(reference)
            .status()
            .unwrap()
            .success());
        assert_eq!(project::digest(path).unwrap(), *sha);
    }
    if let Some(output) = std::env::var_os("CAUSALMED_STAMP_PACKAGE") {
        project::save(stage.path(), &PathBuf::from(output)).unwrap();
    }
}
