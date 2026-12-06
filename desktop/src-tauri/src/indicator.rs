//! H222 — whether Nerva is listening, shown on the tray icon outside the HUD windows.
//!
//! Each HUD window reports the loudest of the hub's listening state (its voice
//! pipeline and satellites) and its own browser mic. The board keeps one state per
//! window and the tray shows the loudest: a menu-bar title while a mic is open
//! (macOS; Linux shows it next to the icon, Windows has no title) and a tooltip that
//! names the state (macOS and Windows; Linux has no tooltip). The surface is
//! read-only: nothing here opens or closes a mic.

use std::sync::Mutex;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Listening {
    Off,
    Armed,
    Listening,
    Thinking,
    Speaking,
}

pub const ENV_LANG: &str = "NERVA_LANG";

pub fn is_romanian(raw: Option<&str>) -> bool {
    raw.is_some_and(|v| {
        let code = v.trim().to_ascii_lowercase();
        code == "ro"
            || code.starts_with("ro-")
            || code.starts_with("ro_")
            || code.starts_with("ro.")
    })
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TrayLabels {
    pub show: &'static str,
    pub hide: &'static str,
    pub handoff: &'static str,
    pub reset: &'static str,
    pub quit: &'static str,
}

pub fn tray_labels(ro: bool) -> TrayLabels {
    if ro {
        TrayLabels {
            show: "Deschide conversația plutitoare",
            hide: "Ascunde conversația plutitoare",
            handoff: "Deschide Nerva",
            reset: "Resetează poziția ferestrei plutitoare",
            quit: "Închide Nerva",
        }
    } else {
        TrayLabels {
            show: "Float chat",
            hide: "Hide floating chat",
            handoff: "Open Nerva",
            reset: "Reset floating layout",
            quit: "Quit Nerva",
        }
    }
}

impl Listening {
    /// Loudest first: an open mic outranks everything else.
    fn rank(self) -> u8 {
        match self {
            Listening::Listening => 4,
            Listening::Armed => 3,
            Listening::Thinking => 2,
            Listening::Speaking => 1,
            Listening::Off => 0,
        }
    }

    pub fn tooltip(self) -> &'static str {
        self.tooltip_for(false)
    }

    pub fn tooltip_for(self, ro: bool) -> &'static str {
        match (self, ro) {
            (Listening::Off, _) => "Nerva",
            (Listening::Armed, false) => "Nerva — mic open for the wake word",
            (Listening::Armed, true) => "Nerva — microfon deschis pentru cuvântul de trezire",
            (Listening::Listening, false) => "Nerva — listening",
            (Listening::Listening, true) => "Nerva — ascultă",
            (Listening::Thinking, false) => "Nerva — thinking",
            (Listening::Thinking, true) => "Nerva — gândește",
            (Listening::Speaking, false) => "Nerva — speaking",
            (Listening::Speaking, true) => "Nerva — vorbește",
        }
    }

    /// Only an open mic earns room in the menu bar.
    pub fn title(self) -> Option<&'static str> {
        self.title_for(false)
    }

    pub fn title_for(self, ro: bool) -> Option<&'static str> {
        match (self, ro) {
            (Listening::Listening, false) => Some("● listening"),
            (Listening::Listening, true) => Some("● ascultă"),
            (Listening::Armed, false) => Some("○ wake word"),
            (Listening::Armed, true) => Some("○ cuvânt de trezire"),
            _ => None,
        }
    }
}

/// A state name from the HUD; anything else is refused.
pub fn parse(state: &str) -> Result<Listening, String> {
    match state {
        "off" => Ok(Listening::Off),
        "armed" => Ok(Listening::Armed),
        "listening" => Ok(Listening::Listening),
        "thinking" => Ok(Listening::Thinking),
        "speaking" => Ok(Listening::Speaking),
        _ => Err("unknown listening state".to_string()),
    }
}

/// One state per reporting window; the tray shows the loudest.
#[derive(Default)]
pub struct Board {
    windows: Mutex<Vec<(String, Listening)>>,
}

impl Board {
    /// Record *label*'s state and return what the tray should now show.
    pub fn report(&self, label: &str, state: Listening) -> Listening {
        let mut windows = self.windows.lock().unwrap_or_else(|e| e.into_inner());
        windows.retain(|(l, _)| l != label);
        windows.push((label.to_string(), state)); // one entry per window; Off ranks lowest
        windows
            .iter()
            .map(|(_, s)| *s)
            .max_by_key(|s| s.rank())
            .unwrap_or(Listening::Off)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_known_states_are_accepted() {
        assert_eq!(parse("listening"), Ok(Listening::Listening));
        assert_eq!(parse("armed"), Ok(Listening::Armed));
        assert_eq!(parse("thinking"), Ok(Listening::Thinking));
        assert_eq!(parse("speaking"), Ok(Listening::Speaking));
        assert_eq!(parse("off"), Ok(Listening::Off));
        for bad in ["", "Listening", "on", "listening ", "mute"] {
            assert!(parse(bad).is_err(), "{bad:?}");
        }
    }

    #[test]
    fn the_tray_names_the_state_and_titles_only_an_open_mic_in_english_and_romanian() {
        assert_eq!(Listening::Listening.title(), Some("● listening"));
        assert_eq!(Listening::Armed.title(), Some("○ wake word"));
        assert_eq!(Listening::Listening.title_for(true), Some("● ascultă"));
        assert_eq!(Listening::Armed.title_for(true), Some("○ cuvânt de trezire"));
        assert_eq!(Listening::Thinking.title_for(true), None);
        assert_eq!(Listening::Speaking.title_for(true), None);
        assert_eq!(Listening::Off.title_for(true), None);
        assert_eq!(Listening::Off.tooltip_for(true), "Nerva");
        assert_eq!(Listening::Listening.tooltip(), "Nerva — listening");
        assert_eq!(Listening::Listening.tooltip_for(true), "Nerva — ascultă");
        assert_eq!(
            Listening::Armed.tooltip(),
            "Nerva — mic open for the wake word"
        );
        assert_eq!(
            Listening::Armed.tooltip_for(true),
            "Nerva — microfon deschis pentru cuvântul de trezire"
        );
        assert!(is_romanian(Some("ro")));
        assert!(is_romanian(Some("ro_RO.UTF-8")));
        assert!(is_romanian(Some("ro-RO")));
        assert!(!is_romanian(Some("en")));
        assert!(!is_romanian(None));
        assert_eq!(tray_labels(false).quit, "Quit Nerva");
        assert_eq!(tray_labels(true).quit, "Închide Nerva");
    }

    #[test]
    fn the_loudest_window_wins_and_a_window_going_quiet_drops_out() {
        let board = Board::default();
        assert_eq!(
            board.report("main", Listening::Thinking),
            Listening::Thinking
        );
        assert_eq!(board.report("floating", Listening::Armed), Listening::Armed);
        assert_eq!(
            board.report("main", Listening::Listening),
            Listening::Listening
        );
        assert_eq!(board.report("main", Listening::Off), Listening::Armed);
        assert_eq!(
            board.report("floating", Listening::Speaking),
            Listening::Speaking
        );
        assert_eq!(board.report("floating", Listening::Off), Listening::Off);
    }
}
