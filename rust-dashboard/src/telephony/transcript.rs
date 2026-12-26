use super::*;
use regex::Regex;
use std::sync::LazyLock;

/// Restore values in text, including nested findings and summaries. The private
/// substitution dictionary itself is never part of a return value.
pub(super) fn restore(value: &mut Value, mapping: Option<&str>) -> Checked<()> {
    let Some(raw) = mapping.filter(|s| !s.is_empty()) else {
        return Ok(());
    };
    if value.is_null() || value.as_str().is_some_and(|s| !s.contains('[')) {
        return Ok(());
    }
    let dictionary: Value = serde_json::from_str(raw)?;
    fn walk(value: &mut Value, entries: &Value) {
        static LABEL: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"\[[A-ZА-ЯЁ]+_\d+\]").unwrap());
        match value {
            Value::String(s) if s.contains('[') => {
                *s = LABEL
                    .replace_all(s, |caps: &regex::Captures<'_>| {
                        let key = &caps[0];
                        entries[key].as_str().unwrap_or(key).to_owned()
                    })
                    .into_owned();
            }
            Value::Object(object) => {
                for item in object.values_mut() {
                    walk(item, entries);
                }
            }
            Value::Array(values) => {
                for item in values {
                    walk(item, entries);
                }
            }
            _ => {}
        }
    }
    walk(value, &dictionary);
    Ok(())
}

fn analysis(v: &View<'_>, id: &str) -> Checked<(Value, String)> {
    let mut stmt = v.db.prepare(
        "SELECT a.result,a.roles,a.pii,a.version,a.model,
                a.secretary AS secretary_ai,m.secretary AS secretary_manual
         FROM call_analysis a LEFT JOIN call_marks m ON m.id=a.id
         WHERE a.id=? AND a.result IS NOT NULL",
    )?;
    let mut rows = stmt.query([id])?;
    let Some(row) = rows.next()? else {
        return Ok((Value::Null, String::new()));
    };
    let mut result: Value = serde_json::from_str(row.get_ref("result")?.as_str()?)?;
    restore(&mut result, row.get_ref("pii")?.as_str_or_null()?)?;
    let fields = result.as_object_mut().ok_or("analysis must be an object")?;
    fields.remove("roles");
    for key in ["version", "model", "secretary_ai", "secretary_manual"] {
        fields.insert(key.into(), value(row, key)?);
    }
    Ok((
        result,
        row.get::<_, Option<String>>("roles")?.unwrap_or_default(),
    ))
}

fn sentences(segments: &Value, roles: &str) -> Checked<Vec<Value>> {
    let mut result = Vec::new();
    for segment in segments.as_array().ok_or("invalid transcript")? {
        let text = segment[2].as_str().unwrap_or_default();
        let mut start = 0;
        let mut punctuation = false;
        for (index, ch) in text.char_indices() {
            if punctuation && ch.is_whitespace() {
                let sentence = text[start..index].trim();
                if !sentence.is_empty() {
                    result.push(json!([segment[0], "", sentence]));
                }
                start = index;
            }
            punctuation = matches!(ch, '.' | '!' | '?' | '…');
        }
        let sentence = text[start..].trim();
        if !sentence.is_empty() {
            result.push(json!([segment[0], "", sentence]));
        }
    }
    // A changed transcription invalidates all role alignment.
    if roles.chars().count() == result.len() {
        for (row, who) in result.iter_mut().zip(roles.chars()) {
            if who != '-' {
                row[1] = who.to_string().into();
            }
        }
    }
    Ok(result)
}

pub(super) fn get(v: &View<'_>, ip: &str) -> Checked<Response> {
    let Some(call) = recording(v)? else {
        return Ok(message(404, "Запись не найдена"));
    };
    if !can_listen(v, call.owner.as_deref()) {
        journal::record(v, &call, ip, "denied")?;
        return Ok(message(403, "Нет прав на эту расшифровку"));
    }
    let transcript=v.db.query_row(
        "SELECT segments,duration FROM call_transcripts WHERE id=? AND engine IS NOT NULL AND engine<>''",
        [&call.id],|r|Ok((r.get::<_,Option<String>>(0)?,r.get::<_,Option<f64>>(1)?))).optional()?;
    let Some((raw, duration)) = transcript else {
        return Ok(message(404, "Расшифровки ещё нет"));
    };
    let segments: Value =
        serde_json::from_str(raw.as_deref().filter(|s| !s.is_empty()).unwrap_or("[]"))?;
    journal::record(v, &call, ip, "read")?;
    let (analysis, roles) = analysis(v, &call.id)?;
    let sentences = sentences(&segments, &roles)?;
    Ok((
        200,
        json!({"id":call.id,"segments":segments,"duration":duration,"sentences":sentences,"analysis":analysis}),
    ))
}
