//! Validation of passages copied from the authenticated retrieval upstream.
//! The copy proves what was returned, not that its claims are true.
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::HashSet;

/// Compare lexical claim + exact provenance, independent of model-chosen IDs
/// and support ordering. This deliberately does not claim semantic deduplication.
pub(crate) fn has_new_claim(current: &[Value], prior: &[Value]) -> Option<bool> {
    fn signatures(checkpoints: &[Value]) -> Option<HashSet<String>> {
        let mut output = HashSet::new();
        for checkpoint in checkpoints {
            for claim in checkpoint.get("claims")?.as_array()? {
                let statement = claim
                    .get("statement")?
                    .as_str()?
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ")
                    .to_lowercase();
                let mut supports = Vec::new();
                for support in claim.get("supports")?.as_array()? {
                    supports.push((
                        support.get("passage_id")?.as_str()?.to_owned(),
                        support.get("quote")?.as_str()?.to_owned(),
                    ));
                }
                supports.sort();
                supports.dedup();
                output.insert(serde_json::to_string(&(statement, supports)).ok()?);
            }
        }
        Some(output)
    }
    let old = signatures(prior)?;
    Some(
        signatures(current)?
            .iter()
            .any(|claim| !old.contains(claim)),
    )
}

/// Normalize the paper tool's coverage structure into the same immutable
/// passage contract as read_document, without fetching or changing its text.
pub(crate) fn normalize_paper_response(response: &mut Value) -> Option<()> {
    if response.pointer("/result/isError")?.as_bool()? {
        return None;
    }
    let raw = response.pointer("/result/content/0/text")?.as_str()?;
    let mut passage: Value = serde_json::from_str(raw).ok()?;
    let paper = passage.get("paper_id")?.as_str()?;
    let hash = passage.get("content_sha256")?.as_str()?;
    let start = passage.pointer("/coverage/start")?.as_u64()?;
    let end = passage.pointer("/coverage/end")?.as_u64()?;
    let total = passage.pointer("/coverage/total_chars")?.as_u64()?;
    let document_id = format!(
        "paper_{:x}",
        Sha256::digest(format!("{paper}:{hash}").as_bytes())
    );
    let passage_id = format!(
        "pass_{:x}",
        Sha256::digest(format!("{document_id}:{start}:{end}").as_bytes())
    );
    passage["document_id"] = document_id.into();
    passage["passage_id"] = passage_id.into();
    passage["start"] = start.into();
    passage["end"] = end.into();
    passage["total_chars"] = total.into();
    *response.pointer_mut("/result/content/0/text")? = serde_json::to_string(&passage).ok()?.into();
    passage_from_response(response)?;
    Some(())
}

pub(crate) fn passage_from_response(response: &Value) -> Option<Value> {
    if response.pointer("/result/isError")?.as_bool()? {
        return None;
    }
    let content = response.pointer("/result/content")?.as_array()?;
    if content.len() != 1 || content[0].get("type")?.as_str()? != "text" {
        return None;
    }
    let raw = content[0].get("text")?.as_str()?;
    let passage: Value = serde_json::from_str(raw).ok()?;
    let id = passage.get("passage_id")?.as_str()?;
    let doc = passage.get("document_id")?.as_str()?;
    let url = passage.get("source_url")?.as_str()?;
    let hash = passage.get("content_sha256")?.as_str()?;
    let text = passage.get("untrusted_source_text")?.as_str()?;
    let start = passage.get("start")?.as_u64()?;
    let end = passage.get("end")?.as_u64()?;
    let total = passage.get("total_chars")?.as_u64()?;
    // Upstream offsets are Unicode scalar positions, not UTF-8 byte offsets.
    if id.is_empty()
        || id.len() > 256
        || doc.is_empty()
        || doc.len() > 256
        || url.is_empty()
        || url.len() > 8192
        || hash.len() != 64
        || !hash.bytes().all(|c| c.is_ascii_hexdigit())
        || end < start
        || end > total
        || end - start != text.chars().count() as u64
        || text.len() > 96_000
    {
        return None;
    }
    Some(passage)
}
pub(crate) fn find_passages_from_response(response: &Value) -> Option<Vec<Value>> {
    if response.pointer("/result/isError")?.as_bool()? {
        return None;
    }
    let content = response.pointer("/result/content")?.as_array()?;
    if content.len() != 1 || content[0].get("type")?.as_str()? != "text" {
        return None;
    }
    let value: Value = serde_json::from_str(content[0].get("text")?.as_str()?).ok()?;
    let matches = value.get("matches")?.as_array()?;
    if matches.len() > 5 {
        return None;
    }
    matches.iter().map(|passage| {
        let wrapper=json!({"result":{"isError":false,"content":[{"type":"text","text":passage.to_string()}]}});
        passage_from_response(&wrapper)
    }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn response(passage: Value) -> Value {
        json!({"result":{"isError":false,"content":[{"type":"text","text":passage.to_string()}]}})
    }
    #[test]
    fn accepts_unicode_and_rejects_malformed_evidence() {
        let value = json!({"passage_id":"pass_1","document_id":"doc_1","source_url":"https://example.org", "content_sha256":"a".repeat(64),"start":0,"end":2,"total_chars":2,"untrusted_source_text":"éa"});
        assert_eq!(
            passage_from_response(&response(value.clone())),
            Some(value.clone())
        );
        let mut bad = value;
        bad["end"] = json!(3);
        assert!(passage_from_response(&response(bad)).is_none());
        assert!(passage_from_response(&json!({"result":{"isError":true}})).is_none());
    }
    #[test]
    fn paper_passage_preserves_actual_text_and_coverage() {
        let mut value = response(
            json!({"paper_id":"1234.12345","source_url":"https://arxiv.org/html/1234.12345","content_sha256":"a".repeat(64),"coverage":{"start":1,"end":3,"total_chars":4},"untrusted_source_text":"éa"}),
        );
        normalize_paper_response(&mut value).unwrap();
        let passage = passage_from_response(&value).unwrap();
        assert_eq!(passage["untrusted_source_text"], "éa");
        assert!(passage["passage_id"].as_str().unwrap().starts_with("pass_"));
        assert_eq!(passage["start"], 1);
    }
    #[test]
    fn changed_checkpoint_and_claim_ids_do_not_manufacture_new_evidence() {
        let first = json!({"claims":[{"id":"old","statement":"  Solar  cost ","supports":[{"passage_id":"p1","quote":"source"}]}]});
        let same = json!({"claims":[{"id":"new","statement":"solar cost","supports":[{"passage_id":"p1","quote":"source"}]}]});
        assert_eq!(
            has_new_claim(std::slice::from_ref(&same), std::slice::from_ref(&first)),
            Some(false)
        );
        let mut material = same;
        material["claims"][0]["statement"] = json!("storage cost");
        assert_eq!(has_new_claim(&[material], &[first]), Some(true));
    }
}
