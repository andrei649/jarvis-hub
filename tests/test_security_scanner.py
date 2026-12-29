"""Tests for the PII / secret scanners (agents/core/security/scanner.py).

These scanners had no direct coverage. This suite locks in:
  * the existing secret + generic-PII regex behaviour (regression guard), and
  * the Romania-specific detectors the docs promise — CNP (national ID) and
    IBAN — which are checksum-validated so they don't fire on arbitrary
    13-digit numbers or IBAN-shaped strings.

The CNP and IBAN constants below are externally verified:
  * CNP 1960620054670 has control digit 0 per the official algorithm;
    flipping it to 5 must be rejected.
  * RO49AAAA1B31007593840000 satisfies ISO 7064 mod-97 (== 1); the same
    string ending in ...0001 does not.
"""

import random
import string
import subprocess
import sys
import time
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.security.scanner import (  # noqa: E402
    _HIGH_ENTROPY_RUN,
    _is_random,
    PIIScanner,
    SecretScanner,
    is_valid_cnp,
    is_valid_iban,
    looks_like_high_entropy_secret,
)
from agents.core.security.guardrails import GuardrailsEngine, SecurityBlockError  # noqa: E402
from agents.core.security.types import RedactionMode, ThreatLevel  # noqa: E402
from agents.core.llm.base import LLMBackend  # noqa: E402


VALID_CNP = "1960620054670"      # control digit 0 (verified)
INVALID_CNP = "1960620054675"    # wrong control digit
VALID_IBAN = "RO49AAAA1B31007593840000"
INVALID_IBAN = "RO49AAAA1B31007593840001"

# Real OpenAI keys are ≥40 chars after the `sk-` prefix (HF-3). Mixed-case +
# digits so it's unambiguously key-shaped.
OPENAI_KEY = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0"


def _names(result):
    return {f.pattern_name for f in result.findings}


# ── SecretScanner ──────────────────────────────────────────────────────────────

class TestSecretScanner:
    def test_detects_common_secrets(self):
        s = SecretScanner()
        samples = {
            "openai_key": OPENAI_KEY,
            "anthropic_key": "sk-ant-abcdefghijklmnopqrstuvwxyz",
            "aws_access_key": "AKIAIOSFODNN7EXAMPLE",
            "github_token": "ghp_" + "a" * 36,
            "private_key": "-----BEGIN RSA PRIVATE KEY-----",
        }
        for expected, text in samples.items():
            names = _names(s.scan(text))
            assert expected in names, f"{expected} not detected in {text!r}"

    def test_detects_additional_secret_formats(self):
        """HF-3: unquoted password, broader PEM, JWT, Bearer token."""
        s = SecretScanner()
        cases = {
            "password_assignment": "password=hunter2longvalue",
            "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----",
            "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4eXoifQ.abcDEF123456",
            "bearer_token": "Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123",
        }
        for expected, text in cases.items():
            names = _names(s.scan(text))
            assert expected in names, f"{expected} not detected in {text!r}"

    def test_clean_text_has_no_findings(self):
        assert SecretScanner().scan("just a normal sentence, nothing secret").clean

    def test_redaction_removes_secret(self):
        s = SecretScanner()
        text = f"my key is {OPENAI_KEY} ok"
        redacted = s.redact(text)
        assert OPENAI_KEY not in redacted
        assert "[REDACTED:openai_key]" in redacted

    # ── HF-3: tightened/added secret patterns ──────────────────────────────

    def test_real_openai_key_detected(self):
        """A ≥40-char OpenAI key fires `openai_key`, not just the catch-all."""
        names = _names(SecretScanner().scan(f"OPENAI_API_KEY={OPENAI_KEY}"))
        assert "openai_key" in names

    def test_short_sk_token_not_openai(self):
        """A short `sk-xxx` token must NOT false-positive as an OpenAI key.

        Real keys are ≥40 chars; a 20-something-char `sk-` prefixed slug is
        almost certainly not a credential, so the specific detector stays quiet.
        """
        short = "sk-abcdefghijklmnopqrst"  # 20 chars after the prefix
        names = _names(SecretScanner().scan(f"see {short} here"))
        assert "openai_key" not in names

    def test_gcp_service_account_detected(self):
        """A GCP service-account JSON key blob is detected by its signature."""
        blob = (
            '{\n'
            '  "type": "service_account",\n'
            '  "project_id": "demo-123",\n'
            '  "private_key": "-----BEGIN PRIVATE KEY-----\\nMIIabc\\n-----END...",\n'
            '  "client_email": "svc@demo-123.iam.gserviceaccount.com"\n'
            '}'
        )
        names = _names(SecretScanner().scan(blob))
        assert "gcp_service_account" in names

    def test_db_connection_string_requires_credentials(self):
        s = SecretScanner()
        # Credential-bearing URL → flagged.
        assert "db_connection_string" in _names(
            s.scan("DATABASE_URL=postgres://user:s3cr3t@db.host:5432/app")
        )
        # Bare scheme://host with no embedded creds → not flagged (low noise).
        assert "db_connection_string" not in _names(
            s.scan("connect to redis://cache.local:6379/0")
        )

    def test_entropy_heuristic_catches_random_token_not_prose(self):
        s = SecretScanner()
        # A random 40-char mixed token → caught by the entropy catch-all.
        random_token = "Zk7Qp2Lm9Xr4Tv1Bn6Wc3Yd8Fg5Hj0Es2Au4Io9z"
        assert "high_entropy_secret" in _names(s.scan(f"token {random_token}"))
        # English prose, even long, stays clean (low per-char entropy, spaced).
        prose = (
            "the quick brown fox jumps over the lazy dog while the sun sets "
            "slowly behind the rolling green hills of the countryside"
        )
        assert "high_entropy_secret" not in _names(s.scan(prose))

    # ── HF-3: system-relevant vendor tokens (Telegram, Google) ─────────────

    def test_telegram_bot_token_detected_and_redacted(self):
        """The Telegram bot token (this system's control channel) is caught
        by its specific pattern and redacted whole — id, colon, and auth."""
        s = SecretScanner()
        auth = ("AaBb12_-Cc" * 4)[:35]      # 35-char base64url auth
        token = f"123456789:{auth}"
        assert len(auth) == 35
        text = f"TELEGRAM_BOT_TOKEN={token}"
        assert "telegram_bot_token" in _names(s.scan(text))
        redacted = s.redact(text)
        assert token not in redacted
        assert "[REDACTED:telegram_bot_token]" in redacted

    def test_telegram_token_shape_not_in_prose(self):
        """A plain `number: word` (wrong auth length) must not false-positive."""
        s = SecretScanner()
        assert "telegram_bot_token" not in _names(
            s.scan("see note 12345678: remember to call the bank tomorrow")
        )

    def test_google_api_key_detected_and_redacted(self):
        s = SecretScanner()
        key = "AIza" + ("Sy0aB1cD2eF" * 4)[:35]   # AIza + 35 chars = 39 total
        assert len(key) == 39
        text = f"GEMINI_API_KEY={key}"
        assert "google_api_key" in _names(s.scan(text))
        redacted = s.redact(text)
        assert key not in redacted
        assert "[REDACTED:google_api_key]" in redacted

    def test_google_api_key_prefix_is_case_sensitive(self):
        """Lowercased `aiza…` (e.g. inside prose) must not match the key format."""
        s = SecretScanner()
        assert "google_api_key" not in _names(
            s.scan("aizawl is a city; aiza" + "x" * 35 + " is not a key")
        )

    def test_entropy_validator_direct(self):
        from agents.core.security.scanner import (
            looks_like_high_entropy_secret,
            shannon_entropy,
        )
        assert looks_like_high_entropy_secret("Zk7Qp2Lm9Xr4Tv1Bn6Wc3Yd8Fg5Hj0Es2Au4Io9z")
        # A 40-char all-lowercase slug is low-diversity → not a secret.
        assert not looks_like_high_entropy_secret("a" * 40)
        assert not looks_like_high_entropy_secret(
            "this is just an ordinary english sentence here"
        )
        assert shannon_entropy("") == 0.0
        assert shannon_entropy("aaaa") == 0.0


# ── a path is not a key ──────────────────────────────────────────────────────

ORDINARY_NAMES = [
    "/home/ana/Documents/Facturi/2026-12/factura-raiffeisen.pdf",
    "/home/ana/Downloads/IMG_20261224_101112.jpg",
    "/Volumes/PHOTO/2026/DSC01234/IMG_2231/album",
    "D:/Work/Raiffeisen/2026/Q4/SEO-Report-Final-v2.docx",
    "/home/ana/projects/shopcheck-ro/app/src/main/java/ro/shopcheck/MainActivity.kt",
    "/var/www/html/wordpress/uploads/2026/12/banner.png",
    "/home/runner/work/jarvis-hub/jarvis-hub/tests/test_h604_curator_folders.py",
    "/srv/nerva/backups/jarvis-backup-20261224T021011_123456Z_a1b2c3.tar.gz.enc",
    "2026-12-24-extras-de-cont-Raiffeisen-lei.pdf",
    "feature/h065-approval-contract-telegram",
    "/home/ana/Documente/Contracte/2026/contract-inchiriere-apartament-Bucuresti.pdf",
    "/home/ana/Documents/Invoices/2026/INV-2026-0042-Digital-Agency.pdf",
    "/home/ana/Pictures/2026/08/PXL_20260814_193022345.jpg",
    "/home/ana/projects/website/public/images/hero-banner-1920x1080.webp",
    "/home/ana/projects/website/src/components/CheckoutForm/CheckoutForm.test.tsx",
    "release/2026-12-24-hotfix-payment-form",
]


@pytest.mark.parametrize("name", ORDINARY_NAMES)
def test_a_path_or_a_dated_name_in_plain_words_is_not_taken_for_a_secret(name):
    scanner = SecretScanner()
    assert not scanner.scan(name).findings and scanner.redact(f"rm {name}") == f"rm {name}"


# Paths of a home and of a home server as people name them, none of them from this repository. The last
# block was written after the scanner was finished, the rest helped to choose its limits.
PERSONAL_PATHS = """
Documents/Auto/2026/Revizie-Skoda-Octavia.pdf|Documents/Notes/2026/meeting-notes-Thursday.md
Pictures/2026/birthday-party-Mihai-5-ani/DSC_0042.jpg|Documente/Retete/2026/sarmale-cu-varza-si-afumatura.md
Documents/Travel/2026/boarding-pass-WizzAir-Bucharest-London.pdf|Pictures/2026/Croatia-Dubrovnik/IMG_0231.jpg
Documente/Asigurari/2026/polita-CASCO-Volkswagen.pdf|projects/website/src/components/Navbar/Navbar.tsx
Books/2026/Dostoyevsky/Crime-and-Punishment.epub|projects/homelab/stacks/jellyfin/docker-compose-2026.yml
Documents/Work/Digitaholic/2026/Proposal-Kaufland-Q3.pptx|Documents/Clients/2026/Google-Ads-Report-August.pdf
Documents/Travel/2025/itinerary-Tokyo-Kyoto.docx|Documents/Kids/2025/poezie-8-Martie-Tudor.docx
stacks/2025/traefik/dynamic-config.yml|Documents/Warranty/2025/Philips-Airfryer-XXL.pdf
Documents/Auto/2024/Renault-Megane-ITP.pdf|Documents/Auto/2024/asigurare-Euroins-RCA.pdf
Pictures/2024/Mamaia-Constanta/IMG_5512.jpg|Pictures/2024/Paris-Eiffel-Tower/DSC00412.JPG
Pictures/2024/Halloween-Party/PXL_20241031_201500.jpg|Pictures/2024/Bunicul-Gheorghe-80-ani/toast.jpg
Documents/Medical/2024/Reteta-Ochelari-Vedere.pdf|Documents/Medical/2024/dentist-Invoice-Crown.pdf
Documents/Medical/2024/Vaccination-Certificate.pdf|Documents/Retete/2024/papanasi-cu-smantana.md
Documents/Retete/2024/Zacusca-de-Vinete.md|Documents/Recipes/2024/Banana-Bread-Walnuts.md
Documents/Recipes/2024/Spaghetti-Carbonara.txt|Documents/Travel/2024/Airbnb-Barcelona-Receipt.pdf
Documents/Travel/2024/Hotel-Budapest-Rezervare.pdf|Documents/Travel/2024/Istanbul-City-Guide.epub
Documents/Bank/2024/Banca-Transilvania-Extras.pdf|Documents/Bank/2024/Mortgage-Schedule-Final.xlsx
Documents/Bank/2024/plata-rate-Decembrie.pdf|Documents/House/2024/Apa-Nova-Factura-Mai.pdf
Documents/House/2024/Bathroom-Tiles-Quote.pdf|Documents/House/2024/Plan-Mansarda-Etaj.dwg
Documents/House/2024/garantie-masina-spalat.pdf|Documents/Work/2024/Annual-Budget-Forecast.xlsx
Documents/Work/2024/Client-Kickoff-Agenda.docx|Documents/Work/2024/Salary-Slip-February.pdf
Documents/Work/2024/raport-vanzari-trimestrul-3.xlsx|Documents/Work/2024/Fisa-Postului-Contabil.docx
Documents/School/2024/Referat-Istorie-Stefan.docx|Documents/School/2024/Geography-Homework.docx
Documents/School/2024/manual-Biologie-clasa-7.pdf|Documents/Legal/2024/Divorce-Papers-Signed.pdf
Documents/Legal/2024/Cerere-Pasaport-Copil.pdf|Documents/Legal/2024/Act-Aditional-Chirie.pdf
Documents/Garden/2024/Compost-Schedule.xlsx|Documents/Pets/2024/Cat-Food-Order-Zooplus.pdf
Documents/Gym/2024/Marathon-Training-Week.pdf|Music/Coldplay/2005-Fix-You.mp3
Music/Radiohead/1997-Karma-Police.flac|Music/Phoenix/1975-Mugur-de-Fluier.flac
Music/Vivaldi/Four-Seasons-1725.flac|Books/Agatha-Christie/Death-on-the-Nile-1937.epub
Books/Rebreanu/Ion-Roman-1920.epub|Books/2024/Atomic-Habits-James-Clear.epub
media/Movies/Oppenheimer-2023/Oppenheimer.mkv|media/Movies/Jurassic-Park-1993/movie.mkv
media/Series/The-Crown/Season-05/episode-02.mkv|media/Series/Friends/Season-10/S10E17.mkv
backups/2024-06-01/immich-library.tar.gz|backups/2024-06-01/truenas-config-export.db
docker/2024/grafana/provisioning/dashboards.yml|docker/2024/prometheus/alert-rules.yml
docker/2024/pihole/custom-dns-records.list|docker/2024/zigbee2mqtt/configuration.yaml
nginx/conf.d/2024/reverse-proxy-Nextcloud.conf|log/fail2ban/2024/sshd-blocked-addresses.log
projects/2024/budget-tracker/src/components/Sidebar.tsx|projects/2024/chess-engine/src/bitboard.rs
projects/2024/LoginForm/components/SubmitButton.tsx|projects/2024/smart-mirror/firmware/display-driver.cpp
Notes/2024/Book-Club-Questions.md|Notes/2024/Doctor-Appointment-Friday.md
Notes/2024/wedding-Guest-List-Table.md|Notes/2024/meditatie-dimineata-Jurnal.md
Notes/2024/Plumber-Phone-Quote.md|Desktop/Screenshots/2024/Screenshot-Netflix-Error.png
Downloads/2024/Windows-11-Installation-Media.iso|Downloads/2024/IKEA-Catalog-Autumn.pdf
Downloads/2024/boarding-pass-Lufthansa.pdf|Downloads/2024/Factura-eMAG-Laptop.pdf
"""


def _taken_for_a_secret(paths):
    return [path for path in paths if looks_like_high_entropy_secret(path)]


def test_few_personal_paths_are_taken_for_a_secret():
    """Nearly all were. What is left has a name far from the words the scanner knows, such as Dostoyevsky."""
    paths = [f"/home/ana/{path}" for line in PERSONAL_PATHS.split() for path in line.split("|")]
    assert len(paths) > 80
    masked = _taken_for_a_secret(paths)
    assert len(masked) <= 0.12 * len(paths), masked


def test_few_paths_of_this_repository_are_taken_for_a_secret():
    """Nearly half were. Half of the ones left are bundles, whose names do hold a random part."""
    root = Path(__file__).resolve().parents[1]
    listed = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=False).stdout.splitlines()
    paths = [f"/home/ana/jarvis-hub/{name}" for name in listed]
    if not paths:
        pytest.skip("this copy of the repository has no git index to list")
    masked = _taken_for_a_secret(paths)
    assert len(masked) < 0.03 * len(paths), f"{len(masked)} of {len(paths)}: {masked[::len(masked) // 20]}"


def test_a_masked_path_still_says_in_which_folder_the_file_is():
    """Only the folders before the part in doubt are shown, and only in a path from the root."""
    scanner, key = SecretScanner(), "Zk7Qp2Lm9Xr4Tv1Bn6Wc3Yd8"
    assert scanner.redact("rm /home/ana/Books/2026/Dostoyevsky/Crime-and-Punishment.epub") == (
        "rm /home/ana/Books/2026/[REDACTED:high_entropy_secret].epub")
    assert scanner.redact(f"cat /home/ana/2026/notes/{key}/more/words") == (
        "cat /home/ana/2026/notes/[REDACTED:high_entropy_secret]")
    # The groups of a key are hidden from the first one on, and a password from its own word on.
    groups = scanner.redact("cat /home/ana/2026/notes/lprr/pyhf/yeiv/njpl")
    assert groups == "cat /home/ana/2026/notes/[REDACTED:high_entropy_secret]"
    for alone in (f"{key}/notes/of/ana", f"/{key}{key}", "/aB3x/Zk7Qp2Lm9Xr4Tv1Bn6Wc3Yd8Hj5Kf0Ls7Pq"):
        assert scanner.redact(alone).strip("/") == "[REDACTED:high_entropy_secret]"
    assert scanner.redact(scanner.redact(f"/home/ana/{key}")) == scanner.redact(f"/home/ana/{key}")


_SMALL, _CAPITAL, _DIGIT = string.ascii_lowercase, string.ascii_uppercase, string.digits
_BOTH, _HEX = _SMALL + _CAPITAL, "0123456789abcdef"
_ANY = _BOTH + _DIGIT
_CONSONANT, _VOWEL = "bcdfghjklmnprstvwz", "aeiou"


def _groups(alphabet, sizes, between="-"):
    """How to make a random text: the characters of each place, "-" or "/" standing for itself."""
    return between.join("#" * size for size in sizes), alphabet


# The random texts that keys, codes and passwords are made of, and how many of a hundred may read as a
# name behind an ordinary path or name. In a pattern "#" is any character of the alphabet; in the others
# "c" is a consonant, "v" a vowel, "l" a small letter, "A" and "C" the same in capitals, "9" a digit.
RANDOM_KEYS = {
    **{f"small letters, {n}": (*_groups(_SMALL, [n]), most) for n, most in
       ((6, 10), (7, 5), (8, 3), (10, 1), (12, 0.3), (16, 0.05), (24, 0.05))},
    **{f"capitals, {n}": (*_groups(_CAPITAL, [n]), most) for n, most in ((8, 3), (12, 0.3), (16, 0.05), (24, 0.05))},
    **{f"small letters and digits, {n}": (*_groups(_SMALL + _DIGIT, [n]), most) for n, most in
       ((6, 4), (7, 1.6), (8, 0.6), (12, 0.05), (16, 0.05))},
    **{f"digits, {n}": (*_groups(_DIGIT, [n]), 0.1) for n in (7, 8, 12, 16)},  # what is left has the form of a date
    **{f"both cases, {n}": (*_groups(_BOTH, [n]), most) for n, most in ((6, 5), (8, 0.8), (12, 0.1), (16, 0.05))},
    **{f"both cases and digits, {n}": (*_groups(_ANY, [n]), most) for n, most in ((6, 2.5), (8, 0.4), (12, 0.1), (16, 0.05))},
    "hex, 8": (*_groups(_HEX, [8]), 0.15), "hex, 10": (*_groups(_HEX, [10]), 0.05),
    "hex, 16": (*_groups(_HEX, [16]), 0.05), "hex, 40": (*_groups(_HEX, [40]), 0.05),
    "base64, 43": (*_groups(_ANY + "+/", [43]), 0.05), "base64url, 43": (*_groups(_ANY + "-_", [43]), 0.05),
    "an id": (*_groups(_HEX, [8, 4, 4, 4, 12]), 0.05),
    # First passwords: a syllable or two, then digits. What is left ends in a year (Vare2019).
    "4 letters and 4 digits": ("llll9999", "", 0.3), "a capital, 3 letters, 4 digits": ("Alll9999", "", 0.6),
    "2 syllables and 4 digits": ("Cvcv9999", "", 1.6), "a syllable and 5 digits": ("Cvc99999", "", 0.2),
    "3 letters and 5 digits": ("lll99999", "", 0.1), "2 capitals and 6 digits": ("AA999999", "", 0.8),
    "6 letters and 2 digits": ("llllll99", "", 1.8), "2 syllables and 2 digits": ("Cvccvc99", "", 14),
    "2 closed syllables and 4 digits": ("Cvccvc9999", "", 0.7), "3 syllables and 4 digits": ("Cvcvcv9999", "", 1.2),
    "3 letters and 4 digits": ("Cvc9999", "", 5), "5 letters to pronounce and 2 digits": ("Cvcvc99", "", 40),
    # Made to be pronounced, without a digit or a capital inside: the letters say that it is a word.
    "4 syllables": ("cvcvcvcv", "", 25), "4 syllables and a capital": ("Cvcvcvcv", "", 65),
    "an Apple password": ("cvccvc-cvCcvc-cvccv9", "", 0.3), "3 groups of 2 syllables": ("cvccvc-cvccvc-cvccvc", "", 0.2),
    "3 groups of 4 small letters": (*_groups(_SMALL, [4] * 3), 0.1), "app password": (*_groups(_SMALL, [4] * 4), 0.05),
    "app password in folders": (*_groups(_SMALL, [4] * 4, "/"), 0.05),
    "3 folders of 4 letters": (*_groups(_SMALL, [4] * 3, "/"), 0.1), "3 folders of 5 letters": (*_groups(_SMALL, [5] * 3, "/"), 0.1),
    "groups of 4, 5 and 4 letters": (*_groups(_SMALL, [4, 5, 4]), 0.5), "groups of 4, 5 and 6 letters": (*_groups(_SMALL, [4, 5, 6]), 0.2),
    "5 groups of 5 capitals": (*_groups(_CAPITAL, [5] * 5), 0.05), "licence key": (*_groups(_CAPITAL + _DIGIT, [5] * 5), 0.05),
    "8 groups of 4": (*_groups(_SMALL + _DIGIT, [4] * 8), 0.05), "secret key": (*_groups(_CAPITAL + _DIGIT, [6, 6, 5, 5, 5, 5]), 0.05),
    "10 groups of 3 letters": (*_groups(_SMALL, [3] * 10), 0.05), "12 groups of 2 letters": (*_groups(_SMALL, [2] * 12), 0.1),
    "4 groups of 4 digits": (*_groups(_DIGIT, [4] * 4), 0.05),
    "BitLocker recovery key": (*_groups(_DIGIT, [6] * 8), 0.05), "10 backup codes": (*_groups(_DIGIT, [8] * 10), 0.05),
    "3 groups of 4 with a capital": ("Alll-Alll-Alll", "", 3), "2 groups of 4 with a capital": ("Alll-Alll", "", 34),
    "2 groups of 5 to pronounce": ("cvcvc-cvcvc", "", 56), "a capital and 7 letters": ("Alllllll", "", 11),
    "3 groups of 5 hex": (*_groups(_HEX, [5] * 3), 0.1),
    # Few and short groups are the weak spot: nothing but a word before them tells them from a name.
    "a meeting code": (*_groups(_SMALL, [3, 4, 3]), 1.8), "groups of 3, 3 and 4 letters": (*_groups(_SMALL, [3, 3, 4]), 2),
    "2 groups of 3 letters": (*_groups(_SMALL, [3, 3]), 16), "4 letters - 4 digits": ("llll-9999", "", 8),
    "2 groups of 4 letters": (*_groups(_SMALL, [4, 4]), 5), "2 groups of 5 letters": (*_groups(_SMALL, [5, 5]), 3.2),
    "2 groups of 5 hex": (*_groups(_HEX, [5] * 2), 0.4), "2 groups of 5": (*_groups(_SMALL + _DIGIT, [5] * 2), 1),
    "2 groups of 4": (*_groups(_SMALL + _DIGIT, [4] * 2), 4), "2 groups of 4 digits": (*_groups(_DIGIT, [4] * 2), 3),
    "4 digits - 6 digits": (*_groups(_DIGIT, [4, 6]), 2.2),
}
# Where such a text really stands, with a word that says what it is.
NAMED_KEYS = {
    "an app password in a folder": ("/home/Ana/mail/app-password/", "app password"),
    "an app password, 16 letters": ("/home/Ana/mail/app-password/", "small letters, 16"),
    "a short password in a folder": ("/home/Ana/2026/passwords/session/", "small letters, 8"),
    "a first password in a folder": ("/home/Ana/2026/passwords/session/", "2 syllables and 4 digits"),
    "a mail password in a name": ("yahoo-app-password-2026-", "small letters, 16"),
    "a licence in a folder": ("/home/ana/licenses/office-2026/", "5 groups of 5 capitals"),
    "a BitLocker file": ("BitLocker-Recovery-Key-", "BitLocker recovery key"),
    "a list of Google codes": ("google-backup-codes-", "10 backup codes"),
    "one Google code": ("/home/ana/google-backup-codes/", "2 groups of 4 digits"),
    "one short number": ("/home/ana/recovery-codes/phone/", "digits, 7"),
    "a GitHub recovery code": ("/home/ana/github-recovery-codes-", "2 groups of 5 hex"),
    "a Discord backup code": ("/home/ana/discord_backup_codes/", "2 groups of 4"),
    "an address with a key": ("/api/v1/keys/session/", "both cases and digits, 16"),
    "a named key": ("nerva-access-key-", "base64url, 43"),
}
_PLACES = {"c": _CONSONANT, "C": _CONSONANT.upper(), "v": _VOWEL, "l": _SMALL, "A": _CAPITAL, "9": _DIGIT}


def _make(made, pattern, alphabet):
    if pattern.strip("#-/") == "":
        drawn = iter(made.choices(alphabet, k=len(pattern)))
        return "".join([next(drawn) if ch == "#" else ch for ch in pattern])
    return "".join([ch if ch == "-" else made.choice(_PLACES[ch]) for ch in pattern])


def _passed(prefix, pattern, alphabet, rate):
    """Assert that no more than *rate* percent of random keys behind *prefix* read as a name."""
    # What passes often shows in few keys. One in 5000 decides nothing at 0.05 %, so the shape that comes
    # closest to that limit gets more.
    closest = pattern == "#" * 16 and alphabet in (_SMALL, _CAPITAL) and rate <= 0.05
    samples = 20000 if closest else 5000 if rate <= 0.2 else 2000
    made = random.Random(f"{prefix}{alphabet}{pattern}")
    keys = [prefix + _make(made, pattern, alphabet) for _ in range(samples)]
    assert sum(any(map(_is_random, _HIGH_ENTROPY_RUN.findall(key))) for key in keys[:200]) > 150, "too short to judge"
    missed = [key for key in keys if not looks_like_high_entropy_secret(key)
              and any(map(_is_random, _HIGH_ENTROPY_RUN.findall(key)))]
    assert 100 * len(missed) <= rate * samples, f"{len(missed)} of {samples}: {missed[:5]}"


@pytest.mark.parametrize("kind", RANDOM_KEYS)
def test_random_text_in_a_path_is_rarely_taken_for_a_word(kind):
    _passed("/home/ana/2026/notes/archive/", *RANDOM_KEYS[kind])


@pytest.mark.parametrize("kind", ["small letters, 12", "small letters, 16", "app password", "5 groups of 5 capitals",
                                  "BitLocker recovery key", "a syllable and 5 digits", "4 letters and 4 digits"])
def test_random_text_in_a_name_is_rarely_taken_for_a_word(kind):
    _passed("copy-of-the-old-phone-from-2026-", *RANDOM_KEYS[kind])


@pytest.mark.parametrize("kind", ["base64, 43", "an id", "10 groups of 3 letters"])
def test_a_key_that_stands_alone_is_practically_never_taken_for_a_name(kind):
    pattern, alphabet, _rate = RANDOM_KEYS[kind]
    _passed("Q7-" if kind == "10 groups of 3 letters" else "", pattern, alphabet, 0.05)


@pytest.mark.parametrize("place", NAMED_KEYS)
def test_a_key_after_a_word_that_names_it_is_practically_never_taken_for_a_name(place):
    prefix, kind = NAMED_KEYS[place]
    _passed(prefix, *RANDOM_KEYS[kind][:2], 0.6 if kind == "small letters, 8" else 0.1)


def test_the_address_of_a_zapier_hook_stays_a_secret():
    made = random.Random("zapier")
    hooks = [f"https://hooks.zapier.com/hooks/catch/{_make(made, '#' * 8, _DIGIT)}/{_make(made, '#' * 7, _SMALL + _DIGIT)}/"
             for _ in range(5000)]
    missed = [hook for hook in hooks if any(map(_is_random, _HIGH_ENTROPY_RUN.findall(hook)))
              and not looks_like_high_entropy_secret(hook)]
    assert len(missed) <= 5, missed[:5]


STATED = [
    "unlock --key {}", "vault --passphrase={}", "api_token: {}", 'the password is "{}"', "parola este {}", '{{"secret": "{}"}}',
    'curl -d "{{\\"passphrase\\": \\"{}\\"}}" https://vault.lan/unlock', "restic --pass {} snapshots", "MASTER_PASS={} ./open.sh",
    "curl https://ana:{}@nas.lan/share", "curl https://{}@nas.lan/share", "sshpass -p {} ssh nas", "mysqldump -p{} crm",
    "unzip -P {} a.zip", "openssl enc -pass pass:{} -in a", "openssl enc -k {} -in a", "redis-cli -a {} ping",
    "curl -u ana:{} https://nas.lan/", "smbclient -U ana%{} //nas/x", "echo {} | docker login --password-stdin",
    "echo '{}' | sudo -S reboot", "**Password**: {}", "password (old): {}", "password -> {}", "KEY == {}", "--secret-id={}",
    "key={{{}}}", "{{'token': u'{}'}}", "parola mea este {}", "codul de recuperare este {}", "fraza de recuperare: {}", "the password for the old laptop is {}", "password:\n  {}",
    "vault login {}", "vault operator unseal {}", "bw unlock {}", "export BW_SESSION=$(bw unlock --raw {})", "vault login -no-print {}", "bw login ana@example.com '{}'", "rclone obscure {}",
    "ansible-vault encrypt_string {}", 'ConvertTo-SecureString "{}"', "wpa_passphrase 'My home' {}", "ldapsearch -x -D cn=a -w {}",
    "ssh-keygen -t ed25519 -N {}", "keytool -list -storepass {}", "htpasswd -bc users ana {}", "security add-generic-password -s nas -w {}",
    "cryptsetup open /dev/sda1 x <<< {}", "echo {} | cryptsetup luksOpen /dev/sda1 x", "printf {} | docker secret create db -",
    "echo {} | pass insert -e mail", "echo {} > pass.txt", "echo '{}' | tee -a ~/.vault-password", "the PIN is {}",
    "codul PIN: {}", "the wifi password at home is still {}",
    "| password | {} |", "<passphrase>{}</passphrase>", "https://nas.lan/login?token={}&x=1", 'dbPass: "{}"']


@pytest.mark.parametrize("line", STATED)
def test_a_passphrase_given_as_a_value_stays_a_secret(line):
    """In plain words it reads as a name; what stands around it says what it is."""
    scanner = SecretScanner()
    for phrase in ("Vessel-Captain-Anthem4-Meadow-Dove", "Vessel_Captain_Anthem_Meadow_Dove_44"):
        assert not looks_like_high_entropy_secret(phrase)
        assert phrase not in scanner.redact(line.format(phrase)) and scanner.scan(line.format(phrase)).findings


@pytest.mark.parametrize("line", [
    "unlock --key {}", "the secret is {}", "parola este in {}", "sshpass -f {}", "scp -p {} nas:", "openssl enc -k {}",
    "restic --password-file {} snapshots", "mkdir -p {}", "ssh-keygen -y -f {}"])
def test_a_path_after_the_same_words_is_shown(line):
    line = line.format(ORDINARY_NAMES[0])
    assert SecretScanner().redact(line) == line
    folder = "mkdir -p Invoices-Raiffeisen-2026-December && git log -p feature/h065-approval-contract-telegram"
    assert SecretScanner().redact(folder) == folder


@pytest.mark.parametrize("line", [
    "echo {} > list.txt", "ls {} | tee out.log", "git log {} > compass.txt", "vault read {}", "bw get {}", "rclone copy {} nas:",
    "ssh-keygen -f {}", "docker run {}", "cat {} | docker build -", "cryptsetup open /dev/sda1 {}", "the pinned file is {}"])
def test_a_name_given_to_the_same_programs_is_shown(line):
    line = line.format("Invoices-Holiday-2026-December-paid")
    assert SecretScanner().redact(line) == line


def test_one_random_part_makes_the_whole_path_a_secret_again():
    scanner, key = SecretScanner(), "Zk7Qp2Lm9Xr4Tv1Bn6Wc3Yd8"
    for name in ORDINARY_NAMES:
        path = f"{name.split('.')[0]}/{key}"
        assert key not in scanner.redact(f"cat {path}") and scanner.scan(path).findings, path
    # The path in front of the key and the one after it are judged for themselves.
    line = scanner.redact(f"cp {ORDINARY_NAMES[0]} /mnt/{key}{key} && ls {ORDINARY_NAMES[1]}")
    assert key not in line and ORDINARY_NAMES[0] in line and ORDINARY_NAMES[1] in line


def test_a_very_long_run_is_judged_quickly():
    started = time.process_time()
    for run in ("aB" * 200_000, "word-" * 80_000 + "Q7", "A" * 400_000 + "b1", "Ab/" * 130_000, "x1" * 200_000,
                "/home/Ana/2026" * 30_000, "/home/ana/notes-2026" * 200):
        looks_like_high_entropy_secret(run)
    assert time.process_time() - started < 2.0


def test_a_text_full_of_paths_is_scanned_quickly():
    """Every line another path, a passphrase after a word, or a word and marks before a name; about half a MB each."""
    scanner = SecretScanner()
    for text in ("\n".join(f"/home/ana/Documents/{n}/invoice-Raiffeisen-paid.pdf" for n in range(9_000)),
                 "token Vessel-Captain-Anthem4-Meadow-Dove\n" * 12_500,
                 ("key=:=:=:=:=:=:=: is = : = is :: " * 3 + "Vessel-Captain-Anthem4-Meadow-Dove\n") * 3_700):
        started = time.process_time()
        scanner.scan(text)
        assert time.process_time() - started < 3.0


# ── PIIScanner: existing patterns (regression) ──────────────────────────────────

class TestPIIScannerExisting:
    def test_email_detected(self):
        assert "email" in _names(PIIScanner().scan("write to andrei@example.com please"))

    def test_us_ssn_detected(self):
        assert "us_ssn" in _names(PIIScanner().scan("SSN 123-45-6789"))

    def test_visa_card_detected(self):
        assert "credit_card_visa" in _names(PIIScanner().scan("card 4111 1111 1111 1111"))

    def test_clean_text(self):
        assert PIIScanner().scan("the meeting is at noon tomorrow").clean


# ── PIIScanner: Romanian CNP ─────────────────────────────────────────────────────

class TestCNP:
    def test_valid_cnp_detected_as_critical(self):
        result = PIIScanner().scan(f"CNP-ul meu este {VALID_CNP}.")
        findings = [f for f in result.findings if f.pattern_name == "ro_cnp"]
        assert len(findings) == 1
        assert findings[0].threat_level == ThreatLevel.CRITICAL
        assert findings[0].matched_text == VALID_CNP

    def test_invalid_checksum_not_flagged(self):
        assert "ro_cnp" not in _names(PIIScanner().scan(f"numar {INVALID_CNP} aici"))

    def test_implausible_date_not_flagged(self):
        # month 99 — structurally impossible, must be rejected even if 13 digits
        assert "ro_cnp" not in _names(PIIScanner().scan("1999999054670"))

    def test_arbitrary_13_digits_rarely_match(self):
        assert "ro_cnp" not in _names(PIIScanner().scan("0000000000000"))

    def test_validator_direct(self):
        assert is_valid_cnp(VALID_CNP)
        assert not is_valid_cnp(INVALID_CNP)
        assert not is_valid_cnp("123")          # too short
        assert not is_valid_cnp("abcdefghijklm")  # non-digit
        # control digit == 10 maps to 1
        assert is_valid_cnp("2990101123452")

    def test_redaction_replaces_valid_leaves_invalid(self):
        s = PIIScanner()
        text = f"valid {VALID_CNP} invalid {INVALID_CNP}"
        redacted = s.redact(text)
        assert VALID_CNP not in redacted
        assert "[REDACTED:ro_cnp]" in redacted
        assert INVALID_CNP in redacted  # untouched — not a real CNP


# ── PIIScanner: Romanian IBAN ────────────────────────────────────────────────────

class TestIBAN:
    def test_valid_iban_detected_as_high(self):
        result = PIIScanner().scan(f"transfer in contul {VALID_IBAN}")
        findings = [f for f in result.findings if f.pattern_name == "ro_iban"]
        assert len(findings) == 1
        assert findings[0].threat_level == ThreatLevel.HIGH

    def test_invalid_checksum_not_flagged(self):
        assert "ro_iban" not in _names(PIIScanner().scan(f"iban {INVALID_IBAN}"))

    def test_lowercase_iban_detected(self):
        assert "ro_iban" in _names(PIIScanner().scan(VALID_IBAN.lower()))

    def test_validator_direct(self):
        assert is_valid_iban(VALID_IBAN)
        assert is_valid_iban("RO49 AAAA 1B31 0075 9384 0000")  # spaces tolerated
        assert not is_valid_iban(INVALID_IBAN)
        assert not is_valid_iban("RO")  # too short

    def test_redaction(self):
        redacted = PIIScanner().redact(f"cont {VALID_IBAN} gata")
        assert VALID_IBAN not in redacted
        assert "[REDACTED:ro_iban]" in redacted


# ── PIIScanner: Romanian phone ───────────────────────────────────────────────────

class TestROPhone:
    @pytest.mark.parametrize("number", [
        "0721234567",
        "+40721234567",
        "0040721234567",
    ])
    def test_variants_detected(self, number):
        assert "ro_phone" in _names(PIIScanner().scan(f"suna-ma la {number}"))

    def test_not_matched_mid_number(self):
        # embedded inside a longer digit run — must not be picked up
        assert "ro_phone" not in _names(PIIScanner().scan("ref 990721234567000"))

    def test_redaction(self):
        redacted = PIIScanner().redact("numar 0721234567 ok")
        assert "0721234567" not in redacted


# ── GuardrailsEngine integration (REDACT / BLOCK) ───────────────────────────────

class _StubBackend(LLMBackend):
    """Returns a canned reply and remembers the prompt it was handed."""

    def __init__(self, reply: str = "ok"):
        self.reply = reply
        self.seen_prompt = None

    async def generate(self, model, prompt, system="", max_tokens=1024, temperature=0.7):
        self.seen_prompt = prompt
        return self.reply


class TestGuardrails:
    async def test_redact_mode_scrubs_cnp_from_output(self):
        backend = _StubBackend(reply=f"Your CNP is {VALID_CNP}.")
        engine = GuardrailsEngine(backend, mode=RedactionMode.REDACT)
        out = await engine.generate("m", "tell me my id")
        assert VALID_CNP not in out
        assert "[REDACTED:ro_cnp]" in out

    async def test_redact_mode_scrubs_cnp_from_input(self):
        backend = _StubBackend(reply="done")
        engine = GuardrailsEngine(backend, mode=RedactionMode.REDACT)
        await engine.generate("m", f"my cnp is {VALID_CNP}")
        assert VALID_CNP not in backend.seen_prompt

    async def test_block_mode_raises_on_secret_input(self):
        engine = GuardrailsEngine(_StubBackend(), mode=RedactionMode.BLOCK)
        with pytest.raises(SecurityBlockError):
            await engine.generate("m", "key: sk-abcdefghijklmnopqrstuvwxyz0123")

    async def test_warn_mode_passes_through(self):
        backend = _StubBackend(reply="clean reply")
        engine = GuardrailsEngine(backend, mode=RedactionMode.WARN)
        out = await engine.generate("m", f"contact andrei@example.com cnp {VALID_CNP}")
        assert out == "clean reply"
