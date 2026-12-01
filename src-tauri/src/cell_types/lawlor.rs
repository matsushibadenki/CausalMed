use crate::{cohorts, datasets, h5ad, project};
use causalmed_core::ResearchStore;
use serde_json::json;
use std::{collections::BTreeSet, path::PathBuf};

#[test]
#[ignore = "requires author-annotated Lawlor H5AD arms"]
fn public_lawlor_annotation_coverage_roundtrip() {
    let arms = PathBuf::from(std::env::var_os("CAUSALMED_LAWLOR_ARMS").unwrap());
    let root = tempfile::tempdir().unwrap();
    let project = project::create(root.path(), "Lawlor PBMC · 24 h", 0).unwrap();
    let worker = h5ad::Worker::new(project.path());
    let scope = worker.project_key().unwrap();
    let mut store = ResearchStore::open(project.path().join("research.sqlite3")).unwrap();
    let mut records = Vec::new();
    let source_url =
        "https://explore.data.humancellatlas.org/projects/efea6426-510a-4b60-9a19-277e52bfa815";
    for (arm, cells) in [("Baseline", 16175), ("CD3_CD28", 21333)] {
        let path = arms.join(format!("Lawlor-{arm}.h5ad"));
        let sha = project::digest(&path).unwrap();
        worker.reserve(300).unwrap();
        worker.run_analysis(
            &h5ad::python_path(),
            h5ad::worker_script(),
            &path,
            &json!({"donorColumn":"Donor_of_Origin","cellTypeColumn":"Celltype_Annotation"}),
            &sha,
        );
        let snapshot = worker.snapshot();
        assert_eq!(snapshot.status, "completed", "{:?}", snapshot.error);
        let report = snapshot.report.unwrap();
        assert_eq!(report["cells"], cells);
        let comp = &report["qc"]["composition"];
        assert_eq!(comp["status"], "complete");
        assert_eq!(comp["missingDonor"], 0);
        assert_eq!(comp["types"].as_array().unwrap().len(), 7);
        let rows = comp["rows"].as_array().unwrap();
        assert_eq!(rows.len(), 10);
        let missing: u64 = rows.iter().map(|r| r["missing"].as_u64().unwrap()).sum();
        assert!(missing > 0);
        eprintln!(
            "{arm}: {} retained, {missing} missing type, 10 donors",
            report["qc"]["retained"]
        );
        let doc = datasets::register(&mut store, &worker, &scope, &sha).unwrap();
        let mut meta = doc
            .datasets
            .iter()
            .find(|r| r.observation.sha256 == sha)
            .unwrap()
            .metadata
            .clone();
        meta.source_url = source_url.into();
        meta.source_version = "HCA deposit · CausalMed Lawlor preparation v1".into();
        meta.citation = "Lawlor et al., 2021, doi:10.3389/fimmu.2021.636720".into();
        meta.notes =
            "24-hour PBMC culture. Author HTO and donor singlets; unassigned cell types retained."
                .into();
        meta.donor_column = "Donor_of_Origin".into();
        meta.cell_type_column = "Celltype_Annotation".into();
        meta.condition_column = "condition".into();
        meta.perturbation_column = "HTO_Classification".into();
        let doc = store.update_dataset(&sha, meta, doc.revision).unwrap();
        let doc = cohorts::capture(&mut store, &worker, &scope, &sha, doc.revision).unwrap();
        let cohort = doc
            .cohorts
            .iter()
            .find(|r| r.observation.source_sha256 == sha)
            .unwrap();
        let mut settings = cohort.settings.clone();
        settings.study_id = "Lawlor2021".into();
        settings.context_id = "PBMC-24h".into();
        settings.is_control = arm == "Baseline";
        settings.perturbation_id = arm.into();
        settings.evidence = source_url.into();
        for m in &mut settings.mappings {
            m.canonical_id = format!("Lawlor2021-{}", m.label);
            m.evidence = "CZI.PBMC.cell.annotations.csv · Donor_of_Origin".into();
        }
        store.update_cohort(&sha, settings, doc.revision).unwrap();
        assert_eq!(project::digest(&path).unwrap(), sha);
        records.push(report);
    }
    let doc = store.snapshot();
    let identities = |idx: usize| {
        doc.cohorts[idx]
            .settings
            .mappings
            .iter()
            .map(|m| m.canonical_id.as_str())
            .collect::<BTreeSet<_>>()
    };
    assert_eq!(identities(0).len(), 10);
    assert_eq!(identities(0), identities(1));
    let stage = project::stage_save(project.path(), &doc, &worker).unwrap();
    let archive = root.path().join("Lawlor-24h.causalmed");
    project::save(stage.path(), &archive).unwrap();
    let unpacked = project::unpack(&archive, root.path()).unwrap();
    let restored = project::validate(unpacked.path()).unwrap();
    assert_eq!(restored.cohorts.len(), 2);
    let restored_worker = h5ad::Worker::new(unpacked.path());
    let ids: Vec<_> = records
        .iter()
        .map(|r| r["selection"]["id"].as_str().unwrap())
        .collect();
    let baseline = restored_worker.export_source(ids[0]).unwrap();
    let treated = restored_worker.export_source(ids[1]).unwrap();
    restored_worker.reserve(120).unwrap();
    restored_worker.compare_history(
        &h5ad::python_path(),
        h5ad::worker_script(),
        baseline,
        treated,
    );
    let comparison = restored_worker.snapshot().comparison.unwrap();
    for (side, report) in ["left", "right"].iter().zip(&records) {
        assert_eq!(
            comparison["composition"][side]["rows"],
            report["qc"]["composition"]["rows"]
        );
    }
    if let Some(output) = std::env::var_os("CAUSALMED_LAWLOR_PACKAGE") {
        project::save(stage.path(), &PathBuf::from(output)).unwrap();
    }
}
