//! A separate, unprivileged window works even when the HTTP server is down.
use crate::{hub_policy, start_hub_then_hud, Shell};
use std::sync::{atomic::Ordering, Mutex};
use tauri::{http, AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};

pub const LABEL: &str = "startup";
pub const SCHEME: &str = "nerva-start";
const ORIGIN: &str = "nerva-start://localhost/";
const DISPLAY_ORIGIN: &str = if cfg!(windows) {
    "http://nerva-start.localhost/"
} else {
    ORIGIN
};

#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub enum Phase {
    #[default]
    Checking,
    Unavailable,
    WindowFailed,
    Ready,
}

impl Phase {
    fn retry(&mut self) -> bool {
        if !matches!(self, Self::Unavailable | Self::WindowFailed) {
            return false;
        }
        *self = Self::Checking;
        true
    }
}

// WebView2 maps the registered scheme to an internal HTTP origin on Windows.
fn route(url: &tauri::Url) -> Option<&str> {
    let path = url
        .as_str()
        .strip_prefix(ORIGIN)
        .or_else(|| url.as_str().strip_prefix(DISPLAY_ORIGIN))?;
    matches!(path, "" | "ro" | "en" | "retry").then_some(path)
}

pub fn open(app: &AppHandle) -> tauri::Result<()> {
    let handle = app.clone();
    WebviewWindowBuilder::new(
        app,
        LABEL,
        WebviewUrl::CustomProtocol(ORIGIN.parse().unwrap()),
    )
    .title("Nerva")
    .inner_size(580., 540.)
    .on_new_window(|_, _| tauri::webview::NewWindowResponse::Deny)
    .on_navigation(move |url| match route(url) {
        Some("retry") => {
            let retry = handle.state::<Mutex<Phase>>().lock().unwrap().retry();
            if retry {
                start_hub_then_hud(&handle, true);
            }
            false
        }
        Some(_) => true,
        None => false,
    })
    .build()?;
    Ok(())
}

pub fn refresh(app: &AppHandle, phase: Phase) {
    *app.state::<Mutex<Phase>>().lock().unwrap() = phase;
    if let Some(window) = app.get_webview_window(LABEL) {
        let result = if phase == Phase::Ready {
            window.destroy()
        } else {
            // A fast failure can arrive while WebView2 still reports about:blank.
            let current = window.url().ok();
            let lang = current
                .as_ref()
                .and_then(route)
                .filter(|path| matches!(*path, "en" | "ro"))
                .unwrap_or_default();
            window.navigate(format!("{DISPLAY_ORIGIN}{lang}").parse().unwrap())
        };
        if let Err(e) = result {
            eprintln!("Nerva startup window: {e}");
        }
    }
}

pub fn serve(
    context: tauri::UriSchemeContext<'_, tauri::Wry>,
    request: http::Request<Vec<u8>>,
) -> http::Response<Vec<u8>> {
    let uri = request.uri();
    if context.webview_label() != LABEL
        || request.method() != http::Method::GET
        || uri.authority().is_none_or(|a| a.as_str() != "localhost")
        || uri.query().is_some()
        || !matches!(uri.path(), "/" | "/ro" | "/en")
    {
        return http::Response::builder()
            .status(404)
            .body(Vec::new())
            .unwrap();
    }
    let app = context.app_handle();
    let ro = match uri.path() {
        "/ro" => true,
        "/en" => false,
        _ => app.state::<Shell>().ro.load(Ordering::SeqCst),
    };
    let phase = *app.state::<Mutex<Phase>>().lock().unwrap();
    let external = hub_policy::parse_mode(std::env::var(hub_policy::ENV_MODE).ok().as_deref())
        == Ok(hub_policy::Mode::External);
    let config = app
        .path()
        .app_config_dir()
        .unwrap_or_default()
        .join(hub_policy::DIR_FILE);
    let log = app.path().app_log_dir().unwrap_or_default().join("hub.log");
    http::Response::builder()
        .header("Content-Type", "text/html; charset=utf-8")
        .header("Cache-Control", "no-store")
        .header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        .body(page(phase, ro, external, &config.to_string_lossy(), &log.to_string_lossy()).into_bytes())
        .unwrap()
}

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

fn page(phase: Phase, ro: bool, external: bool, config: &str, log: &str) -> String {
    let tr = |en: &'static str, ro_text: &'static str| if ro { ro_text } else { en };
    let title = match phase {
        Phase::Checking => tr("Connecting to Nerva", "Conectare la Nerva"),
        Phase::Unavailable => tr(
            "The local service is unavailable",
            "Serviciul local nu răspunde",
        ),
        Phase::WindowFailed => tr(
            "The workspace could not open",
            "Spațiul de lucru nu s-a deschis",
        ),
        Phase::Ready => tr("Nerva is ready", "Nerva este gata"),
    };
    let hint = match phase {
        Phase::Checking => tr("This window closes when the workspace opens. Each connection check can take up to two minutes.", "Fereastra se închide când se deschide spațiul de lucru. Fiecare verificare a conexiunii poate dura până la două minute."),
        Phase::Unavailable => tr("Check the steps below, then try again. Closing this window quits the app.", "Verifică pașii de mai jos, apoi încearcă din nou. Dacă închizi fereastra, aplicația se oprește."),
        Phase::WindowFailed => tr("The service responded. Try opening the workspace again. If this keeps happening, quit and restart the app.", "Serviciul a răspuns. Încearcă să redeschizi spațiul de lucru. Dacă problema persistă, închide și repornește aplicația."),
        Phase::Ready => "",
    };
    let retry = if matches!(phase, Phase::Unavailable | Phase::WindowFailed) {
        format!(
            r#"<a class="retry" href="/retry">{}</a>"#,
            tr("Try again", "Încearcă din nou")
        )
    } else {
        String::new()
    };
    let steps = if external {
        tr("External mode is on. Start your Nerva service manually on port 8080. The desktop app only waits for it.", "Modul extern este activ. Pornește manual serviciul Nerva pe portul 8080. Aplicația desktop așteaptă conectarea.")
            .to_string()
    } else {
        format!("{}<code>{}</code>{}<code>{}</code>{}",
            tr("Start your local Nerva service on port 8080, or let the app start it. For automatic startup, put the full path of your installed Nerva folder on one line in this file.",
               "Pornește serviciul local Nerva pe portul 8080 sau lasă aplicația să îl pornească. Pentru pornire automată, scrie calea completă către folderul de instalare Nerva pe un singur rând în acest fișier."),
            escape(config),
            tr("NERVA_DESKTOP_HUB_DIR takes precedence. Restart the app after changing that variable. If the app started the service, check its local log here.",
               "NERVA_DESKTOP_HUB_DIR are prioritate. Repornește aplicația dacă modifici variabila. Dacă aplicația a pornit serviciul, verifică jurnalul local de aici."),
            escape(log),
            tr("The preceding launch may be in hub.previous.log. Logs can contain private information.",
               "Jurnalul pornirii anterioare poate fi în hub.previous.log. Jurnalele pot conține informații private."))
    };
    let lang = tr("en", "ro");
    let switch = tr(
        r#"<a lang="ro" href="/ro">Română</a>"#,
        r#"<a lang="en" href="/en">English</a>"#,
    );
    let details = tr("Check local setup", "Verifică setările locale");
    let expanded = if phase == Phase::Unavailable {
        "open"
    } else {
        ""
    };
    format!(
        include_str!("startup.html"),
        lang = lang,
        title = title,
        switch = switch,
        hint = hint,
        retry = retry,
        expanded = expanded,
        details = details,
        steps = steps
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_failed_attempt_can_be_retried_once() {
        for mut phase in [Phase::Unavailable, Phase::WindowFailed] {
            assert!(phase.retry());
            assert!(!phase.retry());
        }
        assert!(!Phase::Ready.retry());
    }

    #[test]
    fn startup_navigation_is_exact_and_separate_from_the_hud() {
        for path in ["", "ro", "en", "retry"] {
            let url = format!("{ORIGIN}{path}").parse().unwrap();
            assert_eq!(route(&url), Some(path));
            assert!(!crate::policy::allowed("main", &url));
        }
        for raw in [
            "https://example.org/retry",
            "nerva-start://localhost:81/retry",
            "nerva-start://localhost/retry?q=1",
            "nerva-start://localhost/retry#x",
            "nerva-start://localhost/log",
            "http://127.0.0.1:8080/v2/",
        ] {
            assert_eq!(route(&raw.parse().unwrap()), None);
        }
        #[cfg(windows)]
        assert_eq!(
            route(&"http://nerva-start.localhost/retry".parse().unwrap()),
            Some("retry")
        );
    }

    #[test]
    fn recovery_is_localized_and_paths_are_text_only() {
        let failed = page(Phase::Unavailable, true, false, "<config>", "a&b");
        assert!(failed.contains("Încearcă din nou") && failed.contains("&lt;config&gt;"));
        assert!(failed.contains("a&amp;b") && !failed.contains("<config>"));
        let external = page(
            Phase::Unavailable,
            false,
            true,
            "private-config",
            "private-log",
        );
        assert!(external.contains("External mode") && !external.contains("private-"));
        assert!(!page(Phase::Checking, false, false, "", "").contains("href=\"/retry\""));
    }
}
