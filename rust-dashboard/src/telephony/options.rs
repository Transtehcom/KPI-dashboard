//! Keep choice order in sync with app/call_analysis.py and app/call_feedback.py.
use super::*;

const MANAGER_MODELS: &[(&str, &str)] = &[
    ("gpt-6.3-astra", "GPT-6.3 Astra"),
    ("gpt-6.2-sol", "GPT-6.2 Sol"),
    ("gpt-6.2-astra", "GPT-6.2 Astra"),
    ("gpt-6.1-sol", "GPT-6.1 Sol"),
    ("gpt-6-astra", "GPT-6 Astra"),
    ("gpt-6.1-terra", "GPT-6.1 Terra"),
    ("gpt-6-sol", "GPT-6 Sol"),
    ("gpt-6-luna", "GPT-6 Luna"),
    ("gpt-5.6-sol", "GPT-5.6 Sol"),
    ("gpt-5.6-terra", "GPT-5.6 Terra"),
    ("gpt-5.6-luna", "GPT-5.6 Luna"),
];
const STAFF_MODELS: &[(&str, &str)] = &[
    ("gpt-6.1-terra", "GPT-6.1 Terra"),
    ("gpt-6.2-sol", "GPT-6.2 Sol"),
];
const EFFORTS: &[(&str, &str)] = &[
    ("low", "Низкий"),
    ("medium", "Средний"),
    ("high", "Высокий"),
    ("xhigh", "Очень высокое"),
    ("max", "Максимальный"),
    ("ultra", "Ультра"),
];
pub(super) const CRITERIA: &[(&str, &str)] = &[
    ("transcript", "Текст расшифровки"),
    ("roles", "Кто говорит — сотрудник или клиент"),
    ("call_type", "Тип звонка"),
    ("summary", "Суть разговора"),
    ("secretary", "Секретарь или нужный человек"),
    ("offer", "Предложение и обещание КП"),
    ("agreement", "Договорённость"),
    ("tone", "Интонация сотрудника и клиента"),
    ("next_step", "Следующий шаг"),
    ("prices", "Цены"),
    ("deadlines", "Сроки"),
    ("objections", "Возражения"),
];

fn options(entries: &[(&str, &str)]) -> Value {
    entries
        .iter()
        .map(|&(key, title)| (key.to_owned(), Value::from(title)))
        .collect()
}

pub(crate) fn models(manager: bool) -> Value {
    let models = if manager {
        MANAGER_MODELS
    } else {
        STAFF_MODELS
    };
    let mut levels = json!({});
    for &(key, _) in models {
        let n = if manager {
            EFFORTS.len() - usize::from(key.contains("luna"))
        } else if key == "gpt-6.1-terra" {
            4
        } else {
            3
        };
        levels[key] = options(&EFFORTS[..n]);
    }
    json!({"models":options(models),"efforts":options(EFFORTS),"model_efforts":levels})
}

pub(super) fn criteria() -> Value {
    CRITERIA
        .iter()
        .map(|(key, label)| json!({"key":key,"label":label}))
        .collect()
}
