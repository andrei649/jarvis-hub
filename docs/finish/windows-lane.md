# Banda Windows — triajul jobului `test (windows-latest)`

> Generat de `python scripts/finish.py lane --log <jurnal> --write`. Nu edita de mână:
> clasele, deciziile și motivele se schimbă în `windows-lane.rules.json`, apoi se regenerează.

Sursa: rularea [46192596148](https://github.com/andrei649/jarvis-hub/actions/runs/46192596148), jobul 141126565155, pe `947ce335` (2026-11-28), dinaintea marcajelor din F03. **1187 eșecuri în 152 fișiere, 22 clase.**

O clasă primește una din trei decizii: **reparăm** codul ca să meargă pe Windows, testul e
legitim **doar pe POSIX** (marcat explicit pe platformă, cu motivul scris aici), sau e
**defect real** de produs. „Urmă” înseamnă că mesajul sau traceback-ul testului conține semnătura
clasei; „fișier” înseamnă atribuire după fișierul de test, mai slabă, de confirmat în felie.

| Clasă | Teste | Fișiere | Din care atribuite pe fișier | Decizie | Felie |
|---|---:|---:|---:|---|---|
| [`checkpoint-posix`](#checkpoint-posix) | 189 | 17 | 79 | test legitim doar pe POSIX (marcat explicit, cu motiv) | F03 |
| [`video-posix`](#video-posix) | 185 | 11 | 0 | reparăm codul ca să meargă pe Windows | F04 |
| [`extension-sandbox`](#extension-sandbox) | 89 | 14 | 12 | reparăm codul ca să meargă pe Windows | F05 |
| [`scheduled-scripts-posix`](#scheduled-scripts-posix) | 73 | 9 | 69 | test legitim doar pe POSIX (marcat explicit, cu motiv) | F06 |
| [`file-browser-roots`](#file-browser-roots) | 65 | 1 | 29 | test legitim doar pe POSIX (marcat explicit, cu motiv) | F07 |
| [`selection-leases`](#selection-leases) | 58 | 9 | 0 | defect real de produs | F08 |
| [`voice-command-fixture`](#voice-command-fixture) | 55 | 2 | 25 | reparăm codul ca să meargă pe Windows | F09 |
| [`os-posix-api`](#os-posix-api) | 55 | 11 | 0 | defect real de produs | F11 |
| [`mem-trim-glibc`](#mem-trim-glibc) | 54 | 2 | 0 | test legitim doar pe POSIX (marcat explicit, cu motiv) | F10 |
| [`sqlite-int64`](#sqlite-int64) | 52 | 9 | 0 | defect real de produs | F12 |
| [`install-ownership`](#install-ownership) | 32 | 7 | 31 | test legitim doar pe POSIX (marcat explicit, cu motiv) | F13 |
| [`subprocess-decode`](#subprocess-decode) | 28 | 4 | 28 | reparăm codul ca să meargă pe Windows | F15 |
| [`mode-bits`](#mode-bits) | 27 | 12 | 0 | reparăm codul ca să meargă pe Windows | F14 |
| [`container-entrypoint`](#container-entrypoint) | 25 | 1 | 25 | test legitim doar pe POSIX (marcat explicit, cu motiv) | F16 |
| [`gpg-missing`](#gpg-missing) | 15 | 1 | 0 | netriat încă — se triază în felia proprie | F17 |
| [`symlink-detection`](#symlink-detection) | 12 | 1 | 8 | defect real de produs | F18 |
| [`ssh-terminal`](#ssh-terminal) | 11 | 2 | 11 | netriat încă — se triază în felia proprie | F21 |
| [`crlf`](#crlf) | 10 | 4 | 0 | reparăm codul ca să meargă pe Windows | F19 |
| [`shell-completion`](#shell-completion) | 10 | 1 | 10 | test legitim doar pe POSIX (marcat explicit, cu motiv) | F20 |
| [`path-separator`](#path-separator) | 8 | 2 | 0 | reparăm codul ca să meargă pe Windows | F22 |
| [`tool-file-effects`](#tool-file-effects) | 7 | 3 | 0 | netriat încă — se triază în felia proprie | F23 |
| [`coada-lunga`](#coada-lunga) | 127 | 60 | 0 | netriat încă — se triază în felia proprie | — |

## Marcaje POSIX în vigoare

Testele de mai jos sunt sărite pe platformele unde produsul declară funcția nesuportată.
Fiecare marcaj e legat de steagul de suport al produsului, nu de numele sistemului, deci
testele rulează din nou în ziua în care produsul suportă platforma.

| Marcaj (`tests/platform_marks.py`) | Clasă | Teste | Motiv | Dovada că refuzul e testat |
|---|---|---:|---|---|
| `checkpoint_history_posix` | `checkpoint-posix` | 189 | istoricul de checkpoint-uri blochează prin descriptori de director `O_DIRECTORY`; pe Windows produsul refuză deliberat (`HISTORY_SUPPORTED`) | `tests/test_h011_file_checkpoint_history.py` forțează steagul pe fals și verifică refuzul pe orice platformă; `tests/test_file_mutation_receipts.py` acoperă ramura fără istoric |

## checkpoint-posix

**Istoricul de checkpoint-uri este declarat nesuportat pe Windows** — 189 teste în 17 fișiere.

Cauza: `agents/core/file_checkpoint_history.py:32` fixează `HISTORY_SUPPORTED = sys.platform != "win32" and hasattr(os, "O_DIRECTORY")`; payload-urile, operațiile, mentenanța și diff-ul de sesiune refuză cu `unsupported_platform`.

Decizie: **test legitim doar pe POSIX (marcat explicit, cu motiv)**. Produsul refuză deliberat, închis. Niciun item din linia de sosire nu cere istoricul de checkpoint-uri (itemul 7 a trecut pe Windows fără el), iar decizia din 25 noiembrie interzice lucrul care nu servește un item. Testele implementării POSIX se marchează POSIX; pe Windows rămân testele care dovedesc refuzul. Lipsa funcției pe Windows se consemnează ca limită cunoscută. Verificat local pe Windows la 2026-11-29: toate cele 198 de eșecuri din CI se reproduc; 189 citesc steagul `HISTORY_SUPPORTED` în timpul testului și sunt marcate, iar 9 nu îl citesc deloc, deci pică din alt motiv și au fost scoase din clasă (`not_tests`).

Fișiere: `test_h011_checkpoint_retention_gc.py` (29), `test_h011_checkpoint_owner_pipeline.py` (25), `test_h011_selected_force_restore.py` (19), `test_h011_terminal_group_checkpoint.py` (18), `test_h011_checkpoint_maintenance_executor.py` (17), `test_h011_owned_history_integration.py` (13), `test_h011_checkpoint_payloads.py` (11), `test_h011_file_checkpoint_history.py` (11), `test_h011_checkpoint_operations.py` (9), `test_h011_preappend_commands.py` (9), `test_h084_diff_session_command.py` (8), `test_h011_checkpoint_selection.py` (6), `test_h011_owner_checkpoint_commands.py` (5), `test_h011_checkpoint_inventory.py` (4), `test_action_auth_matrix.py` (3), `test_h011_manual_host_kernel.py` (1), `test_h084_diff_paths_composed.py` (1)

## video-posix

**Citirea video cu domeniu de fișiere refuză tot ce nu e POSIX** — 185 teste în 11 fișiere.

Cauza: `agents/core/video_analysis.py::_read_scoped` ridică `VideoPolicyRefused` când `os.name != "posix"`; clasificatorul uneltei cade, deci `tool_rpc` răspunde `classify_failed` și testele care așteaptă `approval_required` sau `task_id` pică în lanț.

Decizie: **reparăm codul ca să meargă pe Windows**. O singură funcție ține 185 de teste. Depozitul are deja citirea privată pe Windows fără `O_NOFOLLOW` (refuzul punctelor de reparse înainte de `os.open`, folosit în `agents/core/mcp/resources.py`), deci e o portare cu părți proprii, nu o dependență nouă.

Fișiere: `test_h277_video_provider_chain.py` (44), `test_h277_video_empty_retry.py` (35), `test_h277_video_retry.py` (23), `test_h277_vision_normalization.py` (17), `test_h277_video_gemini.py` (16), `test_h277_video_analysis.py` (14), `test_h277_openrouter_video.py` (10), `test_h277_video_boundaries.py` (10), `test_h277_video_fallback.py` (8), `test_g17_hooks.py` (5), `test_h277_gemini_normalization.py` (3)

## extension-sandbox

**Fixture-ul de extensii scrie căi Windows într-un literal Python** — 89 teste în 14 fișiere.

Cauza: `tests/test_extension_runtime.py::_Runner.run` înlocuiește `/workspace/source` cu `str(source_dir)` în sursa scriptului; pe Windows rezultă `C:\Users\...` într-un literal, adică secvențe de escape invalide, iar scriptul iese cu cod diferit de zero.

Decizie: **reparăm codul ca să meargă pe Windows**. Defect de fixture, nu de produs: în producție scriptul rulează în container Linux. Se repară fixture-ul (căi în formă POSIX) ca testele să ruleze și pe Windows. Cauza e dedusă din cod, de confirmat prin reproducere locală.

Fișiere: `test_extension_runtime.py` (33), `test_h566_h571_extension_install.py` (12), `test_h079_extension_command_inspection.py` (11), `test_h079_extension_regrant_fences.py` (8), `test_extension_events.py` (7), `test_h079_activation_hint_persistence.py` (5), `test_v50_runtime_pins.py` (4), `test_h079_required_args_menu.py` (2), `test_h079_restored_composed.py` (2), `test_h079_extension_restart_composed.py` (1), `test_h079_extension_rpc_retirement.py` (1), `test_h079_required_args_composed.py` (1), `test_h283_host_notify_and_hint.py` (1), `test_router_selection_busy.py` (1)

## scheduled-scripts-posix

**Scripturile Python programate cer o țintă locală POSIX** — 73 teste în 9 fișiere.

Cauza: `agents/core/autonomy/jobs_scripts.py:83` ridică `ValueError('scheduled Python scripts currently require a POSIX local target')`; testele vecine pică apoi cu `KeyError` pe lista goală de sarcini.

Decizie: **test legitim doar pe POSIX (marcat explicit, cu motiv)**. Produsul declară limita în clar. Niciun item nu cere scripturi programate. Testele se marchează POSIX; cele atribuite doar pe fișier se verifică individual înainte de marcare.

Fișiere: `test_job_scripts.py` (37), `test_job_monitor.py` (17), `test_job_gates.py` (7), `test_job_workdir.py` (5), `test_h457_unattended_guards.py` (3), `test_h015_job_operations.py` (1), `test_h450_schedule_words.py` (1), `test_job_dispatch.py` (1), `test_job_first_run.py` (1)

## file-browser-roots

**Navigatorul de fișiere nu aprobă niciun folder fără `openat` + `O_NOFOLLOW`** — 65 teste în 1 fișiere.

Cauza: `agents/core/file_browser.py:223` pune `SUPPORTED` pe fals pe Windows, deci `roots()` întoarce listă goală și fixture-ul pică la `fb.roots()[0]`.

Decizie: **test legitim doar pe POSIX (marcat explicit, cu motiv)**. Refuz deliberat, documentat în cod. Testele rutelor se marchează POSIX; pe Windows rămâne testul că lista e goală. Consecință pentru owner, de consemnat: panoul Files din HUD nu arată niciun folder pe Windows.

Fișiere: `test_g21_ops_surfaces.py` (65)

## selection-leases

**Selecția semnată de model cere `fcntl.flock`** — 58 teste în 9 fișiere.

Cauza: `agents/core/llm/providers/selection_gates.py::_acquire` ridică `_Unsupported` fără `fcntl`, `O_NOFOLLOW`, `O_DIRECTORY`, `O_NONBLOCK`. `custom_endpoint_service.create` trece prin `exclusive(..., signed=True)`.

Decizie: **defect real de produs**. Atinge itemul 1 pe mașina ownerului: un endpoint propriu nu se poate crea pe Windows. Are nevoie de o implementare de lease pentru Windows, nu de marcarea testelor.

Fișiere: `test_h367_custom_endpoint_service.py` (23), `test_h367_custom_endpoint_runtime.py` (16), `test_h367_custom_endpoint_store.py` (8), `test_action_auth_matrix.py` (3), `test_h367_custom_endpoint_credentials.py` (2), `test_h686_status_metrics.py` (2), `test_subagent_request_overrides.py` (2), `test_job_model_pins.py` (1), `test_selection_gate_private_root.py` (1)

## voice-command-fixture

**Testele de voce prin comandă externă (Piper, STT)** — 55 teste în 2 fișiere.

Cauza: comanda falsă pornită de teste nu se lansează pe Windows (`[STT error: ...spawn_failed]`), iar înregistrările așteptate lipsesc.

Decizie: **reparăm codul ca să meargă pe Windows**. Vocea locală trebuie să meargă pe mașina ownerului. Se stabilește întâi dacă pică fixture-ul (script fără interpretor) sau lansarea din produs; se repară partea vinovată.

Fișiere: `test_h613_piper_command_voice.py` (51), `test_h517_voice_revision.py` (4)

## os-posix-api

**Cod de produs care apelează `os.fchmod`, `os.getuid`, `os.mkfifo` fără gardă** — 55 teste în 11 fișiere.

Cauza: de exemplu `agents/core/hooks/store.py:351` apelează `os.fchmod(fd, 0o600)`, deci un hook nu se poate defini pe Windows. O parte din eșecuri vin din fixture-uri de test care apelează `os.getuid()` (`tests/test_venv_mutation_guard.py:27`).

Decizie: **defect real de produs**. Apelurile din produs se trec pe ajutorul existent de fișier privat cu ACL; fixture-urile de test care simulează alt proprietar POSIX se marchează POSIX cu motiv. Împărțirea exactă se face în felie.

Fișiere: `test_g17_hooks.py` (35), `test_action_auth_matrix.py` (3), `test_cli_session_transcript.py` (3), `test_h025_skill_sources_cli.py` (3), `test_venv_mutation_guard.py` (3), `test_support_bundle.py` (2), `test_venv_ownership.py` (2), `test_g16_channel_media_sms.py` (1), `test_h079_activation_hints.py` (1), `test_h235_terminal_info.py` (1), `test_h487_consent_claim_revocation.py` (1)

## mem-trim-glibc

**Teste ale lui `malloc_trim` din glibc** — 54 teste în 2 fișiere.

Cauza: `tests/test_h448_mem_trim.py` înlocuiește `os.confstr`, care nu există pe Windows.

Decizie: **test legitim doar pe POSIX (marcat explicit, cu motiv)**. `malloc_trim` e o funcție glibc; pe Windows nu există nimic de eliberat prin ea. Testele se marchează pentru Linux, iar pe Windows rămâne testul că sonda întoarce «indisponibil».

Fișiere: `test_h448_mem_trim.py` (53), `test_g21_ops_surfaces.py` (1)

## sqlite-int64

**Identificatori de fișier pe 64 de biți nesemnați scriși în SQLite** — 52 teste în 9 fișiere.

Cauza: pe Windows `st_dev` și `st_ino` depășesc 2^63 (în jurnal: `st_dev=10974387285115203278`), iar SQLite INTEGER e pe 64 de biți cu semn. `agents/core/kanban/child_store.py` inserează amprenta fișierului și pică; la fel fixture-urile de checkpoint.

Decizie: **defect real de produs**. Pe mașina ownerului `file_write`/`file_delete` dintr-o sarcină copil răspund `enqueue_failed` în loc de `approval_required` (traceback în jurnal, `tool_rpc.py:991` -> `child_store.py:172`). Se repară stocarea, nu testul.

Fișiere: `test_h011_checkpoint_inventory.py` (15), `test_hermes_kanban_resume_boundaries.py` (9), `test_hermes_kanban_child_store.py` (7), `test_hermes_kanban_child_cleanup.py` (5), `test_hermes_kanban_child_recovery.py` (5), `test_hermes_kanban_child_resume.py` (5), `test_hermes_kanban_child_effects.py` (4), `test_h011_checkpoint_selection.py` (1), `test_h084_diff_command.py` (1)

## install-ownership

**Verificarea proprietarului instalării nu e implementată pe Windows** — 32 teste în 7 fișiere.

Cauza: produsul raportează `ownership_unchecked_windows` («Windows ACL ownership inspection is not implemented»); testele așteaptă rezultatul POSIX `checked`, unități systemd sau uid-uri.

Decizie: **test legitim doar pe POSIX (marcat explicit, cu motiv)**. Serviciul systemd și proprietarul pe uid sunt concepte POSIX. Testele lor se marchează POSIX; răspunsul explicit de pe Windows rămâne testat pe Windows.

Fișiere: `test_h089_service_install_and_exit78.py` (8), `test_bootstrap_venv_real_guard.py` (5), `test_venv_ownership.py` (5), `test_h019_service_status.py` (4), `test_h689_install_identity.py` (4), `test_h501_host_posture.py` (3), `test_uninstall.py` (3)

## subprocess-decode

**Pornirea hub-ului în subproces întoarce `stdout=None`** — 28 teste în 4 fișiere.

Cauza: `tests/test_rb2_env_alias_boot.py::_boot` primește `out.stdout is None` de la `subprocess.run(..., text=True)`, semn că firul de citire a murit la decodare.

Decizie: **reparăm codul ca să meargă pe Windows**. Atribuit pe fișier; cauza exactă (codarea ieșirii copilului) se confirmă local. Se repară, pentru că refuzul la pornire pe variabile de mediu contradictorii trebuie dovedit și pe Windows.

Fișiere: `test_rb2_env_alias_boot.py` (17), `test_rb2_review2_fixes.py` (6), `test_rb2_review3_fixes.py` (4), `test_rb2_review_fixes.py` (1)

## mode-bits

**Aserțiuni pe biții de mod 0o600** — 27 teste în 12 fișiere.

Cauza: testele verifică `st_mode & 0o777 == 0o600`; pe Windows confidențialitatea e în ACL, iar `st_mode` arată mereu 0o666.

Decizie: **reparăm codul ca să meargă pe Windows**. Proprietatea testată (fișier privat) există pe Windows prin ACL-ul SDDL și `assert_private_file`. Aserțiunile trec pe un ajutor de test care verifică biții pe POSIX și ACL-ul pe Windows, deci testele rulează pe ambele.

Fișiere: `test_workspace_documents_api.py` (7), `test_session_index_erasure.py` (5), `test_h224_terminal_interaction.py` (3), `test_h381_egress_ledger_persistence.py` (3), `test_hermes_import.py` (2), `test_h025_skill_sources_cli.py` (1), `test_h079_activation_hints.py` (1), `test_h218_archived_chats.py` (1), `test_h658_remote_members.py` (1), `test_hermes_adopt_lane.py` (1), `test_hermes_runtime_distribution.py` (1), `test_skills_api.py` (1)

## container-entrypoint

**Scriptul de intrare al containerului** — 25 teste în 1 fișiere.

Cauza: testele rulează scriptul de intrare al imaginii Docker (`groupmod`, `usermod`, `chown`, `setpriv`).

Decizie: **test legitim doar pe POSIX (marcat explicit, cu motiv)**. Scriptul rulează numai în containerul Linux. Marcat POSIX cu acest motiv.

Fișiere: `test_h573_container_user_and_disabled_service.py` (25)

## gpg-missing

**`gpg --quick-gen-key` iese cu 2 pe runner** — 15 teste în 1 fișiere.

Cauza: fixture-ul din `tests/test_h624_update_apply.py:60` generează o cheie de test; `gpg` există pe runner, dar comanda eșuează.

Decizie: **netriat încă — se triază în felia proprie**. Din jurnal nu reiese dacă e forma căii `GNUPGHOME`, versiunea gpg din Git for Windows sau agentul. Prima sarcină a feliei e reproducerea locală.

Fișiere: `test_h624_update_apply.py` (15)

## symlink-detection

**Livrarea media tratează o cale obișnuită drept symlink** — 12 teste în 1 fișiere.

Cauza: `agents/core/channels/media_delivery.py` întoarce `Refusal(reason='symlink')` pentru un fișier din directorul temporar al runner-ului, cel mai probabil pentru că forma scurtă 8.3 a căii (`RUNNER~1`) diferă de calea rezolvată.

Decizie: **defect real de produs**. Probabil defect real: și calea temporară a ownerului conține un nume scurt (`ANDREI~1`), deci un fișier legitim ar fi refuzat la trimiterea pe Telegram. De confirmat local înainte de reparație.

Fișiere: `test_g16_channel_media_sms.py` (12)

## ssh-terminal

**Revendicarea consimțământului pentru terminal SSH** — 11 teste în 2 fișiere.

Cauza: `tests/test_h487_consent_claim_revocation.py::_approve` primește `descriptor is None`.

Decizie: **netriat încă — se triază în felia proprie**. Atribuit pe fișier; cauza nu reiese din jurnal.

Fișiere: `test_h487_consent_claim_revocation.py` (9), `test_h487_approval_groups.py` (2)

## crlf

**Sfârșituri de linie CRLF** — 10 teste în 4 fișiere.

Cauza: conținut comparat octet cu octet conține `\r\n` pe Windows (checkout cu autocrlf sau scriere în mod text).

Decizie: **reparăm codul ca să meargă pe Windows**. Se fixează sfârșitul de linie la sursă (`newline="\n"` la scriere sau `.gitattributes`), fără a relaxa comparația.

Fișiere: `test_file_read_lines.py` (7), `test_hermes_import.py` (1), `test_hermes_runtime_bump.py` (1), `test_skills_api.py` (1)

## shell-completion

**Verificarea de sintaxă a completărilor de shell** — 10 teste în 1 fișiere.

Cauza: testele rulează `bash -n`, `zsh -n`, `fish -n`; pe runner `bash` este stub-ul WSL («Windows Subsystem for Linux has no installed distributions»).

Decizie: **test legitim doar pe POSIX (marcat explicit, cu motiv)**. Verificarea cere shell-urile respective. Marcat pentru platformele unde shell-ul există; generarea scriptului rămâne testată pe Windows.

Fișiere: `test_cli_shell_completion.py` (10)

## path-separator

**Căutarea de fișiere întoarce căi cu backslash** — 8 teste în 2 fișiere.

Cauza: `file_search` întoarce `src\target_file.py`; testele așteaptă `src/target_file.py`.

Decizie: **reparăm codul ca să meargă pe Windows**. Rezultatul ajunge la model și trebuie să fie același pe orice sistem. Se normalizează în produs la forma POSIX relativă.

Fișiere: `test_file_search.py` (7), `test_hermes_adopt_lane.py` (1)

## tool-file-effects

**`enqueue_failed` la unelte de fișier, fără urma SQLite** — 7 teste în 3 fișiere.

Cauza: același simptom ca la `sqlite-int64`, dar fără traceback-ul de overflow în secțiunea testului.

Decizie: **netriat încă — se triază în felia proprie**. Se reevaluează după F12; foarte probabil dispare odată cu ea.

Fișiere: `test_hermes_kanban_child_effects.py` (4), `test_hermes_kanban_child_resume.py` (2), `test_hermes_kanban_child_recovery.py` (1)

## coada-lunga

**Eșecuri fără semnătură comună** — 127 teste în 60 fișiere.

Decizie: **netriat încă — se triază în felia proprie**.

Fișiere: `test_lsp_rows.py` (18), `test_detached_kernel.py` (9), `test_cli_session_transcript.py` (5), `test_h595_product_interrupt.py` (5), `test_session_kernel_safety.py` (5), `test_h517_local_provider.py` (4), `test_h367_custom_endpoint_routes.py` (3), `test_hermes_adopt_lane.py` (3), `test_subagent_steer.py` (3), `test_archive_snapshot_identity.py` (2), `test_backup_cli.py` (2), `test_backup_h010_review.py` (2), `test_backup_h010_review2.py` (2), `test_backup_inplace_restore.py` (2), `test_config_recovery_h256.py` (2), `test_g17_hooks.py` (2), `test_g1_managed_review.py` (2), `test_generated_artifact_digest.py` (2), `test_h049_named_logs.py` (2), `test_h084_update_status_composed.py` (2), `test_h235_terminal_info.py` (2), `test_h257_config_cli_guards.py` (2), `test_h283_host_notify_and_hint.py` (2), `test_h579_context_refs.py` (2), `test_h594_project_context.py` (2), `test_h624_update_apply.py` (2), `test_hermes_kanban_child_recovery.py` (2), `test_hermes_skill_catalog.py` (2), `test_reality_evidence.py` (2), `test_workspace_extraction_process.py` (2), `test_auth_audit_events.py` (1), `test_bench_nerva_differentiators.py` (1), `test_exec_cache.py` (1), `test_external_secret_sources_h034.py` (1), `test_file_read_lines.py` (1), `test_g15_channel_reliability.py` (1), `test_g18_worktrees_delegation.py` (1), `test_g5_project_verify.py` (1), `test_h011_checkpoint_operations.py` (1), `test_h079_activation_hints.py` (1), `test_h084_diff_command.py` (1), `test_h084_update_progress_reader.py` (1), `test_h273d_provenance_review.py` (1), `test_h277_video_boundaries.py` (1), `test_h27_capability_verification.py` (1), `test_h315d_todo_review.py` (1), `test_h315e_todo_review.py` (1), `test_h318d_skill_review.py` (1), `test_h388_execution_context.py` (1), `test_h492_website_policy.py` (1), `test_h570_capability_consent.py` (1), `test_h586c_image_review.py` (1), `test_h667c_exec_cache_review.py` (1), `test_h674_compaction_hold.py` (1), `test_hermes_import.py` (1), `test_reality_harness.py` (1), `test_selection_gate_private_root.py` (1), `test_session_transcript.py` (1), `test_workspace_integration.py` (1), `test_workspace_llm_fake_server.py` (1)
