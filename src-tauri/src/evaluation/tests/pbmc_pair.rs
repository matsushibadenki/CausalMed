use super::*;

#[test]
#[ignore = "requires CAUSALMED_TEST_PBMC_PAIR prepared by scripts/public_data/prepare_pbmc_pair.py"]
fn public_pbmc_pair_exact_features_and_unreviewed_measurements() {
    review_public_arms(
        "CAUSALMED_TEST_PBMC_PAIR",
        "CAUSALMED_PBMC_REVIEW_PACKAGE",
        false,
    );
}

#[test]
#[ignore = "requires the four public PBMC arms prepared with --paired-arms"]
fn public_pbmc_within_study_paired_controls() {
    review_public_arms(
        "CAUSALMED_TEST_PBMC_ARMS",
        "CAUSALMED_PBMC_ARMS_PACKAGE",
        true,
    );
}

fn review_public_arms(directory: &str, package: &str, paired_arms: bool) {
    let files = std::path::PathBuf::from(std::env::var(directory).unwrap());
    let root = tempfile::tempdir().unwrap();
    let project = project::create(root.path(), "Public PBMC review", 0).unwrap();
    let worker = Worker::new(project.path());
    let scope = worker.snapshot().project_key;
    let mut store = ResearchStore::open(project.path().join("research.sqlite3")).unwrap();
    let feature = "ENSG00000187608"; // ISG15
    let mut arms = vec![
        (
            "GSE303537",
            "no-CD3-CD28_no-CBD_no-TAC",
            true,
            ["H002", "H005"],
            ["GSM9129490", "GSM9129496"],
        ),
        (
            "GSE226572",
            "IFN-beta",
            false,
            ["D34", "D38"],
            ["GSM7079700", "GSM7079708"],
        ),
    ];
    if paired_arms {
        arms.extend([
            (
                "GSE303537",
                "CD3-CD28_no-CBD_no-TAC",
                false,
                ["H002", "H005"],
                ["GSM9129491", "GSM9129497"],
            ),
            (
                "GSE226572",
                "IFN-beta-0h",
                true,
                ["D34", "D38"],
                ["GSM7079694", "GSM7079702"],
            ),
        ]);
    }
    let mut originals = std::collections::HashMap::new();
    for &(study, treatment, control, donors, samples) in &arms {
        let stem = if paired_arms {
            format!("{study}-{treatment}")
        } else {
            study.to_owned()
        };
        let path = files.join(format!("{stem}.h5ad"));
        let sha = project::digest(&path).unwrap();
        assert!(originals.insert(sha.clone(), path.clone()).is_none());
        worker.reserve(600).unwrap();
        worker.run_analysis(
            &h5ad::python_path(),
            h5ad::worker_script(),
            &path,
            &json!({"donorColumn":"donor","geneColumn":"name"}),
            &sha,
        );
        assert_eq!(
            worker.snapshot().status,
            "completed",
            "{:?}",
            worker.snapshot().error
        );
        let doc = datasets::register(&mut store, &worker, &scope, &sha).unwrap();
        let record = doc
            .datasets
            .iter()
            .find(|r| r.observation.sha256 == sha)
            .unwrap();
        let mut metadata = record.metadata.clone();
        metadata.source_url = format!("https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={study}");
        let (citation, notes) = if study == "GSE303537" {
            ("PMID 41252210", "Pre-CBD P2 visit. The selected condition omits CBD and tacrolimus. Healthy volunteers, 72-hour ex vivo preparation. The selected GEO samples report female donors.")
        } else {
            ("PMID 38118407", "Healthy PBMCs from young male donors. Stimulation duration is specified in each source sample. Samples were harvested after 36 hours of culture.")
        };
        metadata.citation = citation.into();
        metadata.notes = notes.into();
        metadata.source_version =
            "CausalMed PBMC recipe v1; GEO file digests in H5AD uns/geo_preparation".into();
        metadata.donor_column = "donor".into();
        metadata.condition_column = "condition".into();
        metadata.perturbation_column = "perturbation".into();
        let doc = store.update_dataset(&sha, metadata, doc.revision).unwrap();
        let doc = cohorts::capture(&mut store, &worker, &scope, &sha, doc.revision).unwrap();
        let cohort = doc
            .cohorts
            .iter()
            .find(|c| c.observation.source_sha256 == sha)
            .unwrap();
        let obs = &cohort.observation;
        assert_eq!(obs.qc_status, "complete");
        assert_eq!(obs.condition_value.as_deref(), Some("PBMC"));
        assert_eq!(obs.perturbation_value.as_deref(), Some(treatment));
        let mut labels: Vec<_> = obs
            .donors
            .iter()
            .filter(|d| d.retained > 0)
            .map(|d| d.label.as_str())
            .collect();
        labels.sort();
        assert_eq!(labels, donors);
        let mut settings = cohort.settings.clone();
        for mapping in &mut settings.mappings {
            let sample = samples[donors
                .iter()
                .position(|label| *label == mapping.label)
                .unwrap()];
            mapping.canonical_id = format!("{study}-{}", mapping.label);
            mapping.evidence =
                format!("https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={sample}");
        }
        settings.evidence = notes.into();
        settings.study_id = study.into();
        settings.partition = if paired_arms {
            "unassigned"
        } else if control {
            "train"
        } else {
            "test"
        }
        .into();
        settings.is_control = control;
        settings.perturbation_id = treatment.into();
        settings.context_id = "PBMC".into();
        store.update_cohort(&sha, settings, doc.revision).unwrap();
    }
    let review = if paired_arms {
        "Donors are paired within each study. The two studies use different stimuli and culture durations. Cell-type composition and donor identities need independent review. No training/test split assigned."
    } else {
        "Raw count features match. Treatment, study, reported sex and culture duration co-vary. Cell composition and assay comparability need independent review."
    };
    store
        .set_evaluation_plan(
            OutcomeSpec {
                feature_id: feature.into(),
                feature_column: "_index".into(),
            },
            review.into(),
            false,
            store.snapshot().revision,
        )
        .unwrap();
    let (ctx, inputs) = jobs(&store.snapshot(), &worker).unwrap();
    worker.reserve(600).unwrap();
    worker.run_outcome(ctx.clone(), inputs);
    let state = worker.snapshot();
    assert_eq!(state.status, "completed", "{:?}", state.error);
    let result: OutcomeResult = serde_json::from_value(state.outcome_report.unwrap()).unwrap();
    assert_eq!(result.inputs.len(), arms.len());
    for row in &result.inputs {
        assert!(row.issues.is_empty());
        assert_eq!(row.matrix, "X");
        assert_eq!(row.feature_count, 36601);
        assert_eq!(row.matched_features, 1);
        assert!(row.feature_space_sha256.is_some());
        assert_eq!(
            row.feature_space_sha256,
            result.inputs[0].feature_space_sha256
        );
        let src = worker.export_source(&row.qc_id).unwrap();
        compare_reference(&src.source, &src.directory, "donor", feature, "name", row);
        eprintln!(
            "{}: retained={} donors={:?}",
            src.source.display(),
            row.retained,
            row.donors
        );
    }
    store.record_outcome(ctx, result).unwrap();
    let eligibility = cohorts::assess(&store.snapshot(), &worker, &scope).unwrap();
    for check in &eligibility.cohorts {
        assert_eq!(check.mapped, 0);
        assert_eq!(check.total, 2);
        assert!(!check.issues.iter().any(|s| matches!(
            s.as_str(),
            "source_unverified"
                | "qc_partial"
                | "qc_unavailable"
                | "condition_unresolved"
                | "perturbation_unresolved"
        )));
    }
    let doc = store.run_real_baseline(eligibility).unwrap();
    let stage = project::stage_save(project.path(), &doc, &worker).unwrap();
    let archive = root.path().join("pair.causalmed");
    project::save(stage.path(), &archive).unwrap();
    let unpacked = project::unpack(&archive, root.path()).unwrap();
    let portable = project::validate(unpacked.path()).unwrap();
    assert_eq!(portable.cohorts.len(), arms.len());
    for cohort in &portable.cohorts {
        let s = &cohort.settings;
        let (_, _, control, donors, samples) = arms
            .iter()
            .find(|(study, treatment, ..)| *study == s.study_id && *treatment == s.perturbation_id)
            .unwrap();
        assert_eq!(s.is_control, *control);
        if paired_arms {
            assert_eq!(s.partition, "unassigned");
        }
        for mapping in &s.mappings {
            let i = donors.iter().position(|id| *id == mapping.label).unwrap();
            assert_eq!(
                mapping.canonical_id,
                format!("{}-{}", s.study_id, donors[i])
            );
            assert!(mapping.evidence.ends_with(samples[i]));
            assert!(!mapping.reviewed);
        }
    }
    let decision = portable.evaluations.last().unwrap();
    assert!(decision.abstained && decision.mae.is_none() && decision.control_mean.is_none());
    for reason in [
        "measurement_unreviewed",
        "donors_unreviewed",
        "semantics_unreviewed",
        "provenance_unreviewed",
    ] {
        assert!(decision.reasons.iter().any(|r| r.code == reason));
    }
    assert!(!decision.reasons.iter().any(|r| matches!(
        r.code.as_str(),
        "feature_space_mismatch" | "matrix_mismatch" | "study_overlap" | "perturbation_overlap"
    )));
    if paired_arms {
        assert!(decision
            .reasons
            .iter()
            .any(|r| r.code == "partition_unassigned"));
    }
    // Portable projects drop local bindings. Reinspect after reconnecting each exact H5AD.
    let restored_worker = Worker::new(unpacked.path());
    let (_, missing) = jobs(&portable, &restored_worker).unwrap();
    assert!(missing
        .as_array()
        .unwrap()
        .iter()
        .all(|j| j["issue"] == "file_changed"));
    for cohort in &portable.cohorts {
        let path = originals.get(&cohort.observation.source_sha256).unwrap();
        restored_worker
            .select_history(&cohort.observation.qc_id)
            .unwrap();
        restored_worker.reserve(600).unwrap();
        restored_worker.run_relink(
            &h5ad::python_path(),
            h5ad::worker_script(),
            path,
            &cohort.observation.source_sha256,
        );
        assert_eq!(restored_worker.snapshot().status, "completed");
    }
    let (ctx, inputs) = jobs(&portable, &restored_worker).unwrap();
    restored_worker.reserve(600).unwrap();
    restored_worker.run_outcome(ctx, inputs);
    let again = restored_worker.snapshot();
    assert_eq!(again.status, "completed", "{:?}", again.error);
    assert_eq!(
        again.outcome_report.unwrap(),
        json!(doc.evaluations[0].outcome)
    );
    if let Some(destination) = std::env::var_os(package) {
        project::save(stage.path(), std::path::Path::new(&destination)).unwrap();
    }
}
