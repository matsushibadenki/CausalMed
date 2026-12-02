use crate::{h5ad::Worker, AppState};
use causalmed_core::{
    cell_types::{LabelRef, LabelReview},
    Document,
};
use serde_json::Value;
use std::collections::HashMap;
use tauri::{Emitter, Manager};

struct Inventory {
    source: String,
    manifest: String,
    labels: Vec<String>,
}

impl Inventory {
    fn from_record(record: Value) -> Result<Self, String> {
        let report = &record["report"];
        let composition = &report["qc"]["composition"];
        if composition["status"] != "complete" {
            return Err("invalid_label_review".into());
        }
        let text = |v: &Value| v.as_str().map(str::to_owned).ok_or("selection_changed");
        Ok(Self {
            source: text(&report["sha256"])?,
            manifest: text(&report["selection"]["manifestSha256"])?,
            labels: serde_json::from_value(composition["types"].clone())
                .map_err(|_| "invalid_label_review")?,
        })
    }

    fn contains(&self, side: &LabelRef) -> bool {
        self.manifest == side.manifest_sha256 && self.labels.contains(&side.label)
    }
}

fn validate_reviews<'a>(
    reviews: impl IntoIterator<Item = &'a LabelReview>,
    mut record: impl FnMut(&str) -> Result<Value, String>,
) -> Result<(), String> {
    let mut inventories = HashMap::new();
    for review in reviews {
        for side in [&review.left, &review.right] {
            let inventory = match inventories.entry(&side.qc_id) {
                std::collections::hash_map::Entry::Occupied(entry) => entry.into_mut(),
                std::collections::hash_map::Entry::Vacant(entry) => {
                    entry.insert(Inventory::from_record(record(&side.qc_id)?)?)
                }
            };
            if !inventory.contains(side) {
                return Err("invalid_label_review".into());
            }
        }
        if inventories[&review.left.qc_id].source == inventories[&review.right.qc_id].source {
            return Err("invalid_label_review".into());
        }
    }
    Ok(())
}

pub fn validate_archives(doc: &Document, worker: &Worker) -> Result<(), String> {
    validate_reviews(&doc.cell_type_reviews, |id| worker.archived_record(id))
}

#[tauri::command]
pub async fn save_cell_type_review(
    app: tauri::AppHandle,
    project_key: String,
    review: LabelReview,
    expected_revision: u64,
) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let state = app.state::<AppState>();
        let _gate = state.project_gate.try_write().map_err(|_| "project_busy")?;
        let worker = state.worker()?;
        worker.require_idle(Some(&project_key))?;
        validate_reviews([&review], |id| worker.history_record(id))?;
        let doc = state
            .store
            .lock()
            .map_err(|_| "state_unavailable")?
            .save_label_review(review, expected_revision)
            .map_err(|e| e.to_string())?;
        let _ = app.emit("document-changed", doc.revision);
        Ok(())
    })
    .await
    .map_err(|_| "storage_error")?
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{h5ad, project, trash};
    use causalmed_core::{cell_types::Decision, ResearchStore};
    use serde_json::json;
    use std::path::PathBuf;

    pub(super) fn compare(worker: &Worker, a: &str, b: &str) -> Value {
        let left = worker.export_source(a).unwrap();
        let right = worker.export_source(b).unwrap();
        worker.reserve(120).unwrap();
        worker.compare_history(&h5ad::python_path(), h5ad::worker_script(), left, right);
        assert_eq!(
            worker.snapshot().status,
            "completed",
            "{:?}",
            worker.snapshot().error
        );
        worker.snapshot().comparison.unwrap()
    }

    #[test]
    #[ignore = "requires public Kang and Heart H5AD paths"]
    fn public_cell_type_review_roundtrip() {
        let root = tempfile::tempdir().unwrap();
        let folder = project::create(root.path(), "Public cell-type label review", 0).unwrap();
        let worker = Worker::new(folder.path());
        let db = folder.path().join("research.sqlite3");
        let mut store = ResearchStore::open(&db).unwrap();
        let mut sides = Vec::new();
        for (var, donor, donors) in [
            ("CAUSALMED_TEST_DONOR_H5AD", "replicate", 8),
            ("CAUSALMED_TEST_HEART_H5AD", "donor", 14),
        ] {
            let path = PathBuf::from(std::env::var(var).unwrap());
            let sha = project::digest(&path).unwrap();
            worker.reserve(300).unwrap();
            worker.run_analysis(
                &h5ad::python_path(),
                h5ad::worker_script(),
                &path,
                &json!({"donorColumn":donor,"cellTypeColumn":"cell_type"}),
                &sha,
            );
            let snapshot = worker.snapshot();
            assert_eq!(snapshot.status, "completed", "{:?}", snapshot.error);
            let report = snapshot.report.unwrap();
            let comp = &report["qc"]["composition"];
            assert_eq!(comp["status"], "complete");
            assert_eq!(comp["rows"].as_array().unwrap().len(), donors);
            let types = comp["types"].as_array().unwrap();
            eprintln!(
                "{}: {} donors, {} labels, retained {}, labels {:?}",
                path.file_name().unwrap().to_string_lossy(),
                donors,
                types.len(),
                report["qc"]["retained"],
                types
            );
            sides.push((
                LabelRef {
                    qc_id: report["selection"]["id"].as_str().unwrap().into(),
                    manifest_sha256: report["selection"]["manifestSha256"]
                        .as_str()
                        .unwrap()
                        .into(),
                    label: if donor == "replicate" {
                        "CD4 T cells"
                    } else {
                        "Lymphoid"
                    }
                    .into(),
                },
                report,
            ));
            assert_eq!(project::digest(&path).unwrap(), sha);
        }
        let review = LabelReview {
            left: sides[0].0.clone(),
            right: sides[1].0.clone(),
            decision: Decision::Uncertain,
            evidence: "Software validation only. The deposited blood and heart labels use different levels of detail. Independent review is pending.".into(),
        };
        let a = &review.left.qc_id;
        let b = &review.right.qc_id;
        let comparison = compare(&worker, a, b);
        assert_eq!(comparison["comparable"], false);
        for (side, (_, report)) in ["left", "right"].iter().zip(&sides) {
            for field in ["types", "rows", "missingDonor"] {
                assert_eq!(
                    comparison["composition"][side][field],
                    report["qc"]["composition"][field]
                );
            }
        }
        validate_reviews([&review], |id| worker.history_record(id)).unwrap();
        let mut bad = review.clone();
        bad.left.label = "absent label".into();
        assert!(validate_reviews([&bad], |id| worker.history_record(id)).is_err());
        let revision = store.snapshot().revision;
        let doc = store.save_label_review(review.clone(), revision).unwrap();
        assert!(store.save_label_review(review.clone(), revision).is_err());
        let mut reversed = review.clone();
        std::mem::swap(&mut reversed.left, &mut reversed.right);
        let doc = store.save_label_review(reversed, doc.revision).unwrap();
        assert_eq!(doc.cell_type_reviews.len(), 1);
        drop(store);
        assert_eq!(
            ResearchStore::open(db)
                .unwrap()
                .snapshot()
                .cell_type_reviews,
            doc.cell_type_reviews
        );
        let scope = worker.project_key().unwrap();
        if let Some(output) = std::env::var_os("CAUSALMED_CELL_TYPE_PACKAGE") {
            let stage = project::stage_save(folder.path(), &doc, &worker).unwrap();
            project::save(stage.path(), &PathBuf::from(output)).unwrap();
        }
        trash::history(&worker, &scope, a, false).unwrap();
        assert!(validate_reviews([&review], |id| worker.history_record(id)).is_err());
        let stage = project::stage_save(folder.path(), &doc, &worker).unwrap();
        let archive = root.path().join("review.causalmed");
        project::save(stage.path(), &archive).unwrap();
        let unpacked = project::unpack(&archive, root.path()).unwrap();
        let portable = project::validate(unpacked.path()).unwrap();
        assert_eq!(portable.cell_type_reviews, doc.cell_type_reviews);
        let restored = Worker::new(unpacked.path());
        trash::history(&restored, &restored.project_key().unwrap(), a, true).unwrap();
        assert_eq!(compare(&restored, a, b), comparison);
        let other = project::create(root.path(), "Other", 0).unwrap();
        assert!(validate_archives(&portable, &Worker::new(other.path())).is_err());
        assert!(ResearchStore::open(other.path().join("research.sqlite3"))
            .unwrap()
            .snapshot()
            .cell_type_reviews
            .is_empty());
    }
}

#[cfg(test)]
mod lawlor;

#[cfg(test)]
mod stamp;

#[cfg(test)]
mod mixed;
