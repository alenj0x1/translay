//! Texts the app itself shows (tray menu, folder picker, errors), in Translay's language.
//!
//! They live in the same catalogues as the page and the server (web/i18n/<lang>.json, keyed by the English text), so
//! tools/i18n.py and tests/test_i18n.py check them too. The language is the one Translay last used or, the first time,
//! Windows' own; English when it is none of them.
//!
//!   t("Quit")                                        → "Salir"
//!   tv("Couldn't start uv: {e}", &[("e", &e)])    variables in braces

use serde_json::Value;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::OnceLock;

const LANGS: [&str; 3] = ["en", "es", "pt"];
static LANG: AtomicUsize = AtomicUsize::new(0);

fn catalog(lang: usize) -> Option<&'static Value> {
    static ES: OnceLock<Value> = OnceLock::new();
    static PT: OnceLock<Value> = OnceLock::new();
    match LANGS[lang] {
        "es" => Some(ES.get_or_init(|| serde_json::from_str(include_str!("../../../web/i18n/es.json")).unwrap_or_default())),
        "pt" => Some(PT.get_or_init(|| serde_json::from_str(include_str!("../../../web/i18n/pt.json")).unwrap_or_default())),
        _ => None,
    }
}

/// Windows' display language, if Translay speaks it; otherwise English.
fn system() -> usize {
    let id = unsafe { windows_sys::Win32::Globalization::GetUserDefaultUILanguage() };
    match id & 0x3ff {
        0x0a => 1,
        0x16 => 2,
        _ => 0,
    }
}

/// Sets the language (None or an unknown one: the system's). True if it changed.
pub fn set(lang: Option<&str>) -> bool {
    let next = lang.and_then(|l| LANGS.iter().position(|x| *x == l)).unwrap_or_else(system);
    LANG.swap(next, Ordering::SeqCst) != next
}

/// The current language's code.
pub fn lang() -> &'static str {
    LANGS[LANG.load(Ordering::SeqCst)]
}

pub fn t(text: &str) -> String {
    let found = catalog(LANG.load(Ordering::SeqCst)).and_then(|c| c.get(text)).and_then(Value::as_str).filter(|s| !s.is_empty());
    found.unwrap_or_else(|| text.split("@@").next().unwrap_or(text)).to_string()
}

pub fn tv(text: &str, vars: &[(&str, &dyn std::fmt::Display)]) -> String {
    vars.iter().fold(t(text), |out, (k, v)| out.replace(&format!("{{{k}}}"), &v.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn texts_follow_the_language() {
        set(Some("en"));
        assert_eq!((t("Quit").as_str(), t("All@@feminine").as_str()), ("Quit", "All"));
        set(Some("pt"));
        assert_eq!(t("Quit"), "Sair");
        assert!(set(Some("es")) && !set(Some("es")));
        assert_eq!((t("Quit").as_str(), t("Open Translay").as_str(), lang()), ("Salir", "Abrir Translay", "es"));  // language-guard: ok
        assert!(tv("Couldn't start uv: {e}", &[("e", &"x")]).ends_with(": x"));
    }
}
