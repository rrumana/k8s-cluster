//! Exact integer-money calculations over explicitly scoped model-supplied inputs.
//! Valid arithmetic is not evidence that the prices or quantities are correct.
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CostRequest {
    estimates: Vec<Estimate>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Estimate {
    id: String,
    component: String,
    scenario: String,
    basis: String,
    unit: String,
    #[serde(default)]
    unit_type: Option<String>,
    #[serde(default)]
    quantity_unit: Option<String>,
    #[serde(default)]
    include_in_total: Option<bool>,
    low_cents: u64,
    high_cents: u64,
    quantity: Option<u32>,
    geography: String,
    as_of: String,
    inclusions: Vec<String>,
    exclusions: Vec<String>,
    assumptions: Vec<String>,
    claim_ids: Vec<String>,
}

pub(crate) fn tool_schema() -> Value {
    let text = json!({"type":"string","minLength":1,"maxLength":512});
    let strings = json!({"type":"array","maxItems":16,"items":text});
    json!({"name":"research_costs","description":"Validate explicit USD cost rows and calculate exact integer-cent subtotals. Supply gross OR incremental costs for each component within a scenario, all inclusions/exclusions, geography/date and supporting claim IDs. Quantity=null preserves an unknown; never invent a quantity. The result validates arithmetic and declared bases, not source truth. Attach estimates to research_checkpoint so their claim references and output are retained.","inputSchema":{"type":"object","additionalProperties":false,"required":["estimates"],"properties":{"estimates":{"type":"array","minItems":1,"maxItems":64,"items":{"type":"object","additionalProperties":false,"required":["id","component","scenario","basis","unit","low_cents","high_cents","quantity","geography","as_of","inclusions","exclusions","assumptions","claim_ids"],"properties":{"id":text,"component":text,"scenario":{"type":"string","enum":["baseline","upgrade"]},"basis":{"type":"string","enum":["gross","incremental"]},"unit":text,"low_cents":{"type":"integer","minimum":0,"maximum":100000000000u64},"high_cents":{"type":"integer","minimum":0,"maximum":100000000000u64},"quantity":{"anyOf":[{"type":"integer","minimum":1,"maximum":1000000},{"type":"null"}]},"geography":text,"as_of":text,"inclusions":strings,"exclusions":strings,"assumptions":strings,"claim_ids":{"type":"array","minItems":1,"maxItems":16,"items":text}}}}}}})
}

pub(crate) fn calculate_costs(arguments: &Value) -> Result<Value, &'static str> {
    calculate_costs_for_policy(arguments, false)
}

pub(crate) fn tool_schema_for_policy(adaptive: bool) -> Value {
    let mut schema = tool_schema();
    if adaptive {
        let row = &mut schema["inputSchema"]["properties"]["estimates"]["items"];
        row["required"].as_array_mut().unwrap().extend([
            json!("unit_type"),
            json!("quantity_unit"),
            json!("include_in_total"),
        ]);
        row["properties"]["unit_type"] = json!({"type":"string","enum":["per_unit","package"],"description":"package is a quoted whole system/package price, so quantity is 1 (or null if unknown). per_unit multiplies by a count in exactly the named unit."});
        row["properties"]["quantity_unit"] = json!({"type":"string","minLength":1,"maxLength":512,"description":"Must match unit exactly after whitespace/case normalization. Convert quantities explicitly first: USD/W times W, never kW."});
        row["properties"]["include_in_total"] = json!({"type":"boolean","description":"True only for the selected non-overlapping estimate for this component/scenario. Alternative source quotes must be false; they are not extra costs."});
        row["properties"]["component"]["description"] = json!(
            "Stable canonical cost boundary, reused across alternative quotes for the same component. Do not rename overlapping estimates to sum them twice."
        );
        schema["description"] = json!(
            "Calculate exact USD row totals with explicit price and quantity units. Whole package quotes use quantity=1. Only include_in_total=true selected rows enter subtotals; alternative source quotes are retained separately. Keep component IDs consistent across quotes. Arithmetic checks cannot prove semantic units, source support or overlapping scope: review these explicitly. Attach rows to a checkpoint with supporting claim IDs."
        );
    }
    schema
}

pub(crate) fn calculate_costs_for_policy(
    arguments: &Value,
    adaptive: bool,
) -> Result<Value, &'static str> {
    let request: CostRequest =
        serde_json::from_value(arguments.clone()).map_err(|_| "invalid cost estimate fields")?;
    if request.estimates.is_empty() || request.estimates.len() > 64 {
        return Err("one through 64 estimates required");
    }
    let valid =
        |s: &str| !s.trim().is_empty() && s.len() <= 512 && !s.chars().any(char::is_control);
    let normalize = |s: &str| {
        s.split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .to_lowercase()
    };
    let mut ids = BTreeSet::new();
    let mut ownership = BTreeSet::new();
    let mut groups: BTreeMap<(String, String), (u64, u64, bool)> = BTreeMap::new();
    let mut rows = Vec::new();
    for e in request.estimates {
        if [&e.id, &e.component, &e.unit, &e.geography, &e.as_of]
            .iter()
            .any(|s| !valid(s))
            || !ids.insert(e.id.clone())
            || !matches!(e.scenario.as_str(), "baseline" | "upgrade")
            || !matches!(e.basis.as_str(), "gross" | "incremental")
            || e.low_cents > e.high_cents
            || e.high_cents > 100_000_000_000
            || e.quantity.is_some_and(|q| q == 0 || q > 1_000_000)
            || e.claim_ids.is_empty()
            || [&e.inclusions, &e.exclusions, &e.assumptions, &e.claim_ids]
                .iter()
                .any(|a| a.len() > 16 || a.iter().any(|s| !valid(s)))
        {
            return Err("invalid cost estimate bounds or metadata");
        }
        let selected = if adaptive {
            let unit_type = e.unit_type.as_deref().ok_or("unit_type is required")?;
            if !matches!(unit_type, "per_unit" | "package") {
                return Err("unit_type must be per_unit or package");
            }
            let quantity_unit = e
                .quantity_unit
                .as_deref()
                .ok_or("quantity_unit is required")?;
            if !valid(quantity_unit) || normalize(quantity_unit) != normalize(&e.unit) {
                return Err(
                    "quantity_unit must match price unit; convert quantities explicitly before multiplication",
                );
            }
            if unit_type == "package" && e.quantity.is_some_and(|q| q != 1) {
                return Err(
                    "a whole package price uses quantity 1; capacity is not the number of packages",
                );
            }
            e.include_in_total.ok_or("include_in_total is required")?
        } else {
            true
        };
        // Both gross and incremental entries for the same component/scenario
        // are ambiguous. Require a distinct, explicit component boundary.
        if selected && !ownership.insert((e.scenario.clone(), normalize(&e.component))) {
            return Err("duplicate component ownership within scenario");
        }
        let totals = e
            .quantity
            .map(|q| (e.low_cents * u64::from(q), e.high_cents * u64::from(q)));
        if selected {
            let group = groups
                .entry((e.scenario.clone(), e.basis.clone()))
                .or_insert((0, 0, true));
            if let Some((low, high)) = totals {
                group.0 = group.0.checked_add(low).ok_or("cost total overflow")?;
                group.1 = group.1.checked_add(high).ok_or("cost total overflow")?;
            } else {
                group.2 = false;
            }
        }
        let mut row = json!({"id":e.id,"component":e.component,"scenario":e.scenario,"basis":e.basis,"unit":e.unit,"low_cents":e.low_cents,"high_cents":e.high_cents,"quantity":e.quantity,"total_low_cents":totals.map(|t|t.0),"total_high_cents":totals.map(|t|t.1),"geography":e.geography,"as_of":e.as_of,"inclusions":e.inclusions,"exclusions":e.exclusions,"assumptions":e.assumptions,"claim_ids":e.claim_ids});
        if adaptive {
            row["unit_type"] = json!(e.unit_type);
            row["quantity_unit"] = json!(e.quantity_unit);
            row["include_in_total"] = json!(selected);
        }
        rows.push(row);
    }
    let totals: Vec<Value> = groups.into_iter().map(|((scenario,basis),(low,high,complete))| json!({"scenario":scenario,"basis":basis,"known_quantity_subtotal_low_cents":low,"known_quantity_subtotal_high_cents":high,"all_quantities_known":complete})).collect();
    Ok(
        json!({"schema_version":if adaptive {2} else {1},"currency":"USD","estimates":rows,"subtotals":totals,"qualification":"Arithmetic and declared ownership checked. Source support, comparability, completeness and assumptions require review. Gross and incremental subtotals are separate and must not be blindly added. Range endpoints are scenario bounds, not statistical confidence intervals."}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    fn row(id: &str) -> Value {
        json!({"id":id,"component":id,"scenario":"upgrade","basis":"incremental","unit":"square foot","low_cents":12345,"high_cents":23456,"quantity":2000,"geography":"test region","as_of":"2026-11","inclusions":["labor"],"exclusions":["tax"],"assumptions":[],"claim_ids":["claim-1"]})
    }
    #[test]
    fn exact_totals_preserve_unknown_quantities_and_separate_bases() {
        let mut unknown = row("basement");
        unknown["quantity"] = Value::Null;
        let mut base = row("baseline");
        base["scenario"] = json!("baseline");
        base["basis"] = json!("gross");
        let result = calculate_costs(&json!({"estimates":[row("wiring"),unknown,base]})).unwrap();
        assert_eq!(result["estimates"][0]["total_low_cents"], 24_690_000u64);
        assert_eq!(result["estimates"][1]["total_low_cents"], Value::Null);
        assert_eq!(result["subtotals"].as_array().unwrap().len(), 2);
        assert_eq!(result["subtotals"][1]["all_quantities_known"], false);
    }
    #[test]
    fn rejects_duplicate_ownership_and_incompatible_numeric_inputs() {
        let mut duplicate = row("different_id");
        duplicate["component"] = json!(" WIRING ");
        duplicate["basis"] = json!("gross");
        assert!(calculate_costs(&json!({"estimates":[row("wiring"),duplicate]})).is_err());
        for (key, value) in [
            ("quantity", json!(0)),
            ("low_cents", json!(0.5)),
            ("high_cents", json!(1)),
            ("claim_ids", json!([])),
            ("basis", json!("probably incremental")),
        ] {
            let mut bad = row("test");
            bad[key] = value;
            assert!(calculate_costs(&json!({"estimates":[bad]})).is_err());
        }
    }

    #[test]
    fn adaptive_package_units_and_alternative_quotes_cannot_silently_multiply_totals() {
        let mut package = row("pv-system");
        package["unit"] = json!("10 kW system");
        package["quantity_unit"] = json!("10 kW system");
        package["unit_type"] = json!("package");
        package["include_in_total"] = json!(true);
        package["quantity"] = json!(10);
        package["low_cents"] = json!(2630100);
        package["high_cents"] = json!(2630100);
        assert!(
            calculate_costs_for_policy(&json!({"estimates":[package.clone()]}), true)
                .unwrap_err()
                .contains("quantity 1")
        );
        package["quantity"] = json!(1);
        let mut alternative = package.clone();
        alternative["id"] = json!("pv-other-quote");
        alternative["include_in_total"] = json!(false);
        let result = calculate_costs_for_policy(
            &json!({"estimates":[package.clone(),alternative.clone()]}),
            true,
        )
        .unwrap();
        assert_eq!(result["estimates"][0]["total_low_cents"], 2630100);
        assert_eq!(
            result["subtotals"][0]["known_quantity_subtotal_low_cents"],
            2630100
        );
        alternative["include_in_total"] = json!(true);
        assert!(
            calculate_costs_for_policy(&json!({"estimates":[package,alternative]}), true).is_err()
        );
        let mut watt = row("pv-per-watt");
        watt["unit"] = json!("W");
        watt["quantity_unit"] = json!("kW");
        watt["unit_type"] = json!("per_unit");
        watt["include_in_total"] = json!(true);
        assert!(
            calculate_costs_for_policy(&json!({"estimates":[watt]}), true)
                .unwrap_err()
                .contains("convert quantities")
        );
    }
}
