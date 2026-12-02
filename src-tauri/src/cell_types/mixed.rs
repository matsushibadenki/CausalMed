use super::{tests::compare, Inventory};
use crate::{
    datasets,
    h5ad::{self, Worker},
    project,
};
use causalmed_core::ResearchStore;
use serde_json::json;
use std::path::PathBuf;

#[test]
#[ignore = "requires prepared Lawlor and STAMP H5AD files"]
fn public_mixed_annotation_roundtrip() {
    let root = tempfile::tempdir().unwrap();
    let project = project::create(root.path(), "24-hour PBMC annotation review", 0).unwrap();
    let worker = Worker::new(project.path());
    let mut store = ResearchStore::open(project.path().join("research.sqlite3")).unwrap();
    let scope = worker.project_key().unwrap();
    let lawlor = PathBuf::from(std::env::var_os("CAUSALMED_LAWLOR_ARMS").unwrap())
        .join("Lawlor-Baseline.h5ad");
    let stamp =
        PathBuf::from(std::env::var_os("CAUSALMED_STAMP_SAMPLES").unwrap()).join("GSM8814960.h5ad");
    let mut reports = Vec::new();
    for (path, options) in [
        (
            &lawlor,
            json!({"donorColumn":"Donor_of_Origin","cellTypeColumn":"Celltype_Annotation"}),
        ),
        (&stamp, json!({"cellTypeColumn":"deposited_cluster"})),
    ] {
        let sha = project::digest(path).unwrap();
        worker.reserve(300).unwrap();
        worker.run_analysis(
            &h5ad::python_path(),
            h5ad::worker_script(),
            path,
            &options,
            &sha,
        );
        let state = worker.snapshot();
        assert_eq!(state.status, "completed", "{:?}", state.error);
        let doc = datasets::register(&mut store, &worker, &scope, &sha).unwrap();
        let mut meta = doc
            .datasets
            .iter()
            .find(|r| r.observation.sha256 == sha)
            .unwrap()
            .metadata
            .clone();
        meta.condition_column = "condition".into();
        if path == &lawlor {
            meta.name = "Lawlor · 24 h baseline".into();
            meta.source_url = "https://explore.data.humancellatlas.org/projects/efea6426-510a-4b60-9a19-277e52bfa815".into();
            meta.donor_column = "Donor_of_Origin".into();
            meta.cell_type_column = "Celltype_Annotation".into();
            meta.perturbation_column = "HTO_Classification".into();
        } else {
            meta.name = "STAMP · 24 h control r1".into();
            meta.source_url =
                "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSM8814960".into();
            meta.notes = "Deposited layout clusters. Replicate-to-donor mapping unverified.".into();
            meta.perturbation_column = "perturbation".into();
        }
        store.update_dataset(&sha, meta, doc.revision).unwrap();
        reports.push(state.report.unwrap());
        assert_eq!(project::digest(path).unwrap(), sha);
    }
    let lawlor_counts = &reports[0]["qc"]["composition"];
    let stamp_counts = &reports[1]["qc"]["composition"];
    assert_eq!(lawlor_counts["rows"].as_array().unwrap().len(), 10);
    assert_eq!(reports[0]["qc"]["retained"], 15076);
    assert_eq!(stamp_counts["retained"], 26123);
    assert_eq!(stamp_counts["types"].as_array().unwrap().len(), 25);
    let ids: Vec<_> = reports
        .iter()
        .map(|r| r["selection"]["id"].as_str().unwrap())
        .collect();
    let result = compare(&worker, ids[0], ids[1]);
    assert_eq!(result["comparable"], false);
    assert!(result.get("composition").is_none());
    for (side, report) in ["left", "right"].into_iter().zip(&reports) {
        let summary = &result["annotationSummaries"][side];
        assert_eq!(
            summary["manifestSha256"],
            report["selection"]["manifestSha256"]
        );
        for (key, value) in report["qc"]["composition"].as_object().unwrap() {
            assert_eq!(&summary[key], value);
        }
    }
    assert!(Inventory::from_record(worker.history_record(ids[1]).unwrap()).is_err());
    let stage = project::stage_save(project.path(), &store.snapshot(), &worker).unwrap();
    let package = root.path().join("mixed.causalmed");
    project::save(stage.path(), &package).unwrap();
    let unpacked = project::unpack(&package, root.path()).unwrap();
    let doc = project::validate(unpacked.path()).unwrap();
    assert!(doc.cell_type_reviews.is_empty());
    assert!(doc.cohorts.is_empty());
    let restored = Worker::new(unpacked.path());
    assert_eq!(compare(&restored, ids[0], ids[1]), result);
    let reverse = compare(&restored, ids[1], ids[0]);
    assert_eq!(
        reverse["annotationSummaries"]["left"],
        result["annotationSummaries"]["right"]
    );
    assert_eq!(
        reverse["annotationSummaries"]["right"],
        result["annotationSummaries"]["left"]
    );
    let other = project::create(root.path(), "Independent project", 0).unwrap();
    let isolated = Worker::new(other.path());
    assert!(ids.iter().all(|id| isolated.export_source(id).is_err()));
    if let Some(output) = std::env::var_os("CAUSALMED_MIXED_PACKAGE") {
        project::save(stage.path(), &PathBuf::from(output)).unwrap();
    }
}
