//! Score a month from source facts. Source records, comments and other details
//! never need to cross the FFI boundary just to calculate a payment.
use serde_json::{json, Value};

pub(crate) const EPS: f64 = 1e-9;

/// Match the compensated summation used for Python floating-point amounts.
#[derive(Default)]
pub(crate) struct Sum(f64, f64);

impl Sum {
    pub(crate) fn add(&mut self, value: f64) {
        let next = self.0 + value;
        self.1 += if self.0.abs() >= value.abs() {
            (self.0 - next) + value
        } else {
            (value - next) + self.0
        };
        self.0 = next;
    }

    pub(crate) fn value(&self) -> f64 {
        self.0 + self.1
    }
}

pub(crate) fn fraction(pct: f64) -> f64 {
    (pct * 100.0 + 0.5).floor().clamp(0.0, 100.0) / 100.0
}

fn integer(x: f64) -> i64 {
    x.round_ties_even() as i64
}

// The business rule first removes noise at 12 decimals, then rounds half up
// to tenths of a percent, and finally half up to whole percent. Do both latter
// steps in decimal units so ties such as 0.7245 don't depend on a float product.
fn double_round(x: f64) -> f64 {
    let digits = format!("{:.12}", x.abs());
    let Some(scaled) = digits.replace('.', "").parse::<u64>().ok() else {
        return x;
    };
    let tenths = (scaled.saturating_add(500_000_000)) / 1_000_000_000;
    ((tenths + 5) / 10) as f64 / 100.0 * x.signum()
}

pub(crate) fn ratio(code: &str, component: &Value) -> Option<f64> {
    let actual = component["fact"].as_f64()?;
    let target = component["target"].as_f64()?;
    if code == "logistics_request_speed" {
        // This source supplies a decimal ratio based on exact numerator/denominator.
        if let Some(exact) = component["pct"].as_f64() {
            return Some(exact);
        }
    }
    if code == "on_time_delivery" && actual > target {
        return Some(((1.0 - actual) / (1.0 - target)).max(0.0));
    }
    let value = if component["op"].as_str().unwrap_or(">=") == ">=" {
        if target <= 0.0 {
            1.0
        } else {
            actual / target
        }
    } else if actual <= target + EPS {
        1.0
    } else if target <= 0.0 {
        0.0
    } else {
        target / actual
    };
    Some(if code == "logistics_delivery" {
        value.min(1.0)
    } else {
        value
    })
}

struct Performance {
    pct: Option<f64>,
    missing: bool,
    awaiting_manual: bool,
    pay_known: bool,
}

fn performance(item: &Value) -> Option<Performance> {
    let equal_mean = item["aggregation"] == "equal_mean";
    let pay_known = equal_mean && item["pay_known_components"] == true;
    let code = item["code"].as_str()?;
    let mut count = 0;
    let mut missing = false;
    let mut awaiting_manual = false;
    let mut minimum: Option<f64> = None;
    let mut sum = Sum::default();
    for c in item["components"].as_array()? {
        if c["informative"] == true {
            continue;
        }
        count += 1;
        if let Some(pct) = ratio(code, c) {
            minimum = Some(minimum.map_or(pct, |v| v.min(pct)));
            sum.add(pct.clamp(0.0, 1.0));
        } else {
            missing = true;
            awaiting_manual |= matches!(
                c["source"].as_str(),
                Some("Оценка руководителя" | "1С + ввод руководителя" | "Ввод руководителя")
            );
        }
    }
    let pct = minimum.map(|v| {
        if !equal_mean {
            v
        } else if missing && !pay_known {
            double_round(v)
        } else {
            double_round(sum.value() / count as f64)
        }
    });
    Some(Performance {
        pct,
        missing,
        awaiting_manual,
        pay_known,
    })
}

struct Policy {
    proportional: bool,
    pay_when_no_data: bool,
    in_progress: bool,
    draft: bool,
    absent: bool,
    bonus: f64,
}

fn nonempty(v: &Value) -> bool {
    v.as_bool()
        .unwrap_or_else(|| v.as_str().is_some_and(|s| !s.is_empty()))
}

impl Policy {
    fn item(&self, raw: &Value) -> Option<Value> {
        let amount = integer(self.bonus * raw["weight"].as_f64()?);
        let mut item = json!({
            "code":raw["code"],"n":raw["n"],"title":raw["title"],"weight":raw["weight"],
            "amount":amount,"pct":null,"status":"absent","payout":0
        });
        let draft = self.draft || raw["draft"] == true;
        if self.absent && !draft {
            return Some(item);
        }

        let Performance {
            mut pct,
            missing,
            awaiting_manual,
            pay_known,
        } = performance(raw)?;
        let (mut status, mut payout);
        if let Some(value) = pct {
            let met = value >= 1.0 - EPS;
            payout = if self.proportional {
                if !missing || pay_known {
                    amount as f64 * fraction(value)
                } else {
                    0.0
                }
            } else if met {
                amount as f64
            } else {
                0.0
            };

            status = if met {
                "met"
            } else if self.proportional && value > 0.0 {
                "partial"
            } else if value >= 0.8 - EPS {
                "close"
            } else {
                "fail"
            };
            if missing && !pay_known {
                if awaiting_manual {
                    status = "awaiting";
                } else if self.proportional {
                    status = "nodata";
                }
            }
            if !self.proportional && !missing {
                if let Some(share) = raw["payout_share"].as_f64() {
                    pct = Some(share);
                    payout = amount as f64 * share;
                    status = if share >= 1.0 - EPS {
                        "met"
                    } else if share > EPS {
                        "partial"
                    } else {
                        "fail"
                    };
                }
            }
        } else {
            status = if awaiting_manual {
                "awaiting"
            } else {
                "nodata"
            };
            payout = if !self.proportional && self.pay_when_no_data {
                amount as f64
            } else {
                0.0
            };
        }

        if self.in_progress {
            status = match status {
                "fail" => "progress_fail",
                "close" => "progress_close",
                "nodata" => "progress_nodata",
                s => s,
            };
        }
        if draft {
            status = "draft";
            pct = None;
            payout = 0.0;
        }
        if raw["payout_pending"] == true {
            status = "awaiting";
            payout = 0.0;
        }
        if let Some(state) = raw["hr_state"].as_str().filter(|s| !s.is_empty()) {
            if matches!(state, "hr_observing" | "awaiting") && pct.is_some() {
                item["estimated_payout"] = json!(integer(payout));
            }
            status = state;
            payout = 0.0;
        }
        if nonempty(&raw["penalty_zero"]) {
            status = "penalty_zero";
            pct = Some(0.0);
            payout = 0.0;
        }
        item["status"] = json!(status);
        item["pct"] = json!(pct.map(|p| p.min(1.0)));
        item["payout"] = json!(integer(payout));
        if raw["code"] == "hr_vacancy_time" && nonempty(&raw["hr_note"]) {
            item["hr_note"] = raw["hr_note"].clone();
        }
        Some(item)
    }
}

pub(crate) fn compute(input: &Value) -> Option<Value> {
    let month = input["month"].as_str()?;
    let employee = &input["employee"];
    let pos = &input["position"];
    let cfg = &input["payout"];
    let mode = cfg["mode"].as_str().unwrap_or("binary");
    let start = pos["active_from"].as_str().unwrap_or_default();
    let before = month < start;
    let draft = before || pos["draft"] == true;
    let wd = input["wd"].as_i64()?;
    let absent = wd > 0 && input["days"].as_i64()? >= wd;
    let amount = |key: &str| {
        if before || pos[key].is_null() {
            json!(0)
        } else {
            pos[key].clone()
        }
    };
    let bonus = amount("kpi_bonus");
    let policy = Policy {
        proportional: mode == "proportional",
        pay_when_no_data: cfg["pay_when_no_data"] == true,
        in_progress: input["in_progress"] == true,
        draft,
        absent,
        bonus: bonus.as_f64()?,
    };
    let issues = if before {
        vec![json!(format!(
            "Начисления действуют с {start}. За этот период премия не начисляется."
        ))]
    } else {
        pos["setup_issues"].as_array().cloned().unwrap_or_default()
    };
    let mut warnings = Vec::new();
    if !draft {
        warnings.extend(issues.first().cloned());
    }
    let mut zero_all = Vec::new();
    let mut items = Vec::new();
    let mut subtotal = 0i64;
    let mut met = 0usize;
    for spec in input["items"].as_array()? {
        let derived;
        let raw = if spec.get("data").is_some() {
            derived = super::sources::derive(spec, input)?;
            &derived
        } else {
            spec
        };
        let item = policy.item(raw)?;
        subtotal = subtotal.checked_add(item["payout"].as_i64()?)?;
        met += usize::from(item["status"] == "met");
        if item["status"] != "absent" {
            if nonempty(&raw["zero_all"]) {
                zero_all.push(raw["zero_all"].clone());
            }
            if let Some(messages) = raw["warnings"].as_array() {
                warnings.extend_from_slice(messages);
            }
        }
        items.push(item);
    }
    let total = if zero_all.is_empty() { subtotal } else { 0 };
    let share = if policy.bonus == 0.0 {
        json!(0)
    } else {
        json!(total as f64 / policy.bonus)
    };
    let mut result = json!({
        "login":employee["login"],"name":employee["name"],"position":employee["position"],
        "position_title":pos["title"],"department":pos["department"],
        "salary":amount("salary"),"kpi_bonus":bonus,"month":month,"draft":draft,"setup_issues":issues,
        "working_days":wd,"working_days_elapsed":input["wd_elapsed"],"in_progress":policy.in_progress,
        "payout_mode":mode,"zero_all":zero_all,"warnings":warnings,"payout":total,
        "payout_before_zero":subtotal,"share":share,"met_count":met,"item_count":items.len(),"absent":absent
    });
    if !draft && month < pos["fund_from"].as_str().unwrap_or_default() {
        result["outside_fund"] = json!(true);
    }
    result["items"] = Value::Array(items);
    Some(result)
}
