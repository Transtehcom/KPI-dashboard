//! Read the isolated queue without launching workers, changing job states, or
//! scheduling automation. Its producers and Python scheduler are separate.
use super::*;

pub(super) fn settings(v: &View<'_>) -> Checked<Value> {
    let mut statement=v.db.prepare(
        "SELECT enabled,model,effort,fast,period,revision,author,updated FROM call_auto_settings WHERE id=1"
    )?;
    let mut rows = statement.query([])?;
    let mut result = if let Some(row) = rows.next()? {
        let mut data = fields(
            row,
            &[
                "enabled", "model", "effort", "fast", "period", "revision", "author", "updated",
            ],
        )?;
        data["enabled"] = row.get::<_, bool>("enabled")?.into();
        data["fast"] = row.get::<_, bool>("fast")?.into();
        data
    } else {
        json!({"model":"gpt-6.1-sol","effort":"high","fast":true,"period":"today",
            "enabled":false,"revision":0,"author":null,"updated":null})
    };
    result["time"] = "17:30".into();
    result["timezone"] = "UTC+05:00".into();
    Ok(result)
}

fn timezone(v: &View<'_>) -> Checked<String> {
    let delta: i64 = v.db.query_row(
        "SELECT CAST(round((julianday('now','localtime')-julianday('now'))*1440) AS INTEGER)",
        [],
        |r| r.get(0),
    )?;
    let sign = if delta < 0 { '-' } else { '+' };
    let minutes = delta.unsigned_abs();
    Ok(format!("UTC{sign}{:02}{:02}", minutes / 60, minutes % 60))
}

pub(super) fn listing(v: &View<'_>) -> Checked<Value> {
    let mut statement=v.db.prepare(
        "SELECT j.id,j.force,j.model,j.effort,j.author,j.created,j.run_at,j.started,j.finished,
                j.status,j.total,j.done,j.failed,j.skipped,j.current,j.message,j.errors,j.fast,j.skip_processed,
                EXISTS(SELECT 1 FROM call_feedback_rechecks r WHERE r.id=j.id) AS feedback_recheck
         FROM call_processing_jobs j
         WHERE j.status IN ('queued','running','cancelling') OR j.id IN (
             SELECT id FROM call_processing_jobs WHERE status NOT IN ('queued','running','cancelling')
             ORDER BY created DESC,rowid DESC LIMIT 100)
         ORDER BY j.created DESC,j.rowid DESC"
    )?;
    let mut rows = statement.query([])?;
    let mut jobs = Vec::new();
    let mut pending = false;
    let mut running = false;
    while let Some(row) = rows.next()? {
        let mut item = fields(
            row,
            &[
                "id",
                "force",
                "model",
                "effort",
                "author",
                "created",
                "run_at",
                "started",
                "finished",
                "status",
                "total",
                "done",
                "failed",
                "skipped",
                "current",
                "message",
                "errors",
                "fast",
                "skip_processed",
            ],
        )?;
        item["errors"] = serde_json::from_str(
            item["errors"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or("[]"),
        )?;
        item["feedback_recheck"] = row.get::<_, bool>("feedback_recheck")?.into();
        pending |= item["status"] == "queued";
        running |= item["status"] == "running" || item["status"] == "cancelling";
        jobs.push(item);
    }
    let raw = &v.cfg["call_records"]["analysis_workers"];
    let workers = raw
        .as_i64()
        .or_else(|| raw.as_str()?.parse().ok())
        .unwrap_or(3)
        .clamp(1, 8);
    Ok(json!({
        "jobs":jobs,"workers":workers,"running":running,"pending":pending,
        "timezone":timezone(v)?,"busy":false,"auto":settings(v)?
    }))
}
