# Coada de finalizare Nerva

> **8 decembrie 2026.** Începe cu SW-01 din [backlog](../../BACKLOG.md#daily-use-after-hermes--2026-12-08). [Planul de trecere de la Hermes](../WORKSHOP_ROADMAP.md) și [auditul celor 697 de funcții](../research/2026-12-08-hermes-audit.md) continuă dezvoltarea după această etapă. Starea F rămâne istoricul obiectivelor de mai jos.

„Gata” înseamnă cele nouă comportamente din
[decizia din 2026-11-25](../decisions/2026-11-25-nerva-finish-line.md). Coada de mai jos urmărește acele nouă comportamente. Lucrul aprobat pe 2 decembrie pentru Atelier și comparația între produse este în [foaia de parcurs](../WORKSHOP_ROADMAP.md).

Reguli:

- O felie = o ramură = un PR = o decizie de revert.
- Fiecare felie numește itemul servit. Valori admise: `1`–`9`, `igiena` (linia de igienă a
  deciziei: CI verde pe main, `status_sync --check`, rânduri de backlog închise) sau
  `decizie:AAAA-LL-ZZ` (o eliminare aprobată de owner la acea dată). Fără item, felia nu intră.
- `dovada` conține comenzile exacte, între backtick-uri; `python scripts/finish.py prove <felie>`
  le rulează pe toate. `dovada-ci` numește joburile de CI care trebuie să fie verzi și nu se
  rulează local.
- Stări: `urmeaza`, `in-lucru`, `in-review`, `gata`, `blocat-owner`.
- `python scripts/finish.py status` afișează itemii, coada și starea CI pe main.

## Itemi

Dovezile de produs provin din verificările de la 2026-12-02–2026-12-05. Starea CI pentru itemul 9 este cea de la `ab59b204` (rularea `47499117513`, toate cele 6 joburi `ci.yml` verzi pe `main`, urmată de #1512–#1514); detaliile sunt în
[FINISH_LINE_STATUS.md](../FINISH_LINE_STATUS.md).

| # | Comportament | Stare |
|---|---|---|
| 1 | Mai multe AI-uri într-un loc, local și cloud | așteaptă ownerul (cont ChatGPT) |
| 2 | Memorie pe termen lung legată de vault | trecut pe Windows |
| 3 | Mai multe sarcini deodată | trecut pe Windows |
| 4 | Auto-îmbunătățire | trecut pe Windows |
| 5 | Învață skill-uri noi | trecut pe Windows |
| 6 | Folosește un dispozitiv (browser guvernat) | trecut pe Windows |
| 7 | Word și Excel din chat | trecut pe Windows |
| 8 | Unelte profesionale (Blender, MCP) | așteaptă ownerul (aplicații deschise) |
| 9 | HUD Ledger pe main cu CI verde | trecut pe main (rularea 47499117513 pe `ab59b204`: toate cele 6 joburi `ci.yml` verzi, inclusiv Windows și Ubuntu) |

## F01 · scheletul: coada, banda Windows, scripts/finish.py
- item: igiena
- stare: gata
- ramura: claude/finish-skeleton
- cai: docs/finish/QUEUE.md, docs/finish/windows-lane.md, docs/finish/windows-lane.rules.json, scripts/finish.py, tests/test_finish_script.py, docs/FINISH_LINE_STATUS.md, project-status.json
- dovada: `python -m pytest tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python scripts/finish.py status --offline`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)` cu pasul de număr de teste
- rollback: revert la PR; nu conține cod de produs
- depinde: -

## F02 · main verde: HUD E2E (PR #1434)
- item: 9
- stare: gata
- ramura: claude/fix-report-width-e2e
- cai: frontend/e2e/workspace-report-width.spec.ts, frontend/e2e/workshop-export.spec.ts
- dovada: `gh run list --workflow e2e.yml --branch claude/fix-report-width-e2e --limit 1 --json conclusion,headSha,databaseId`
- dovada-ci: `e2e.yml` verde pe capul ramurii (rularea 46231088380, `3472d923`) și pe main după îmbinare (rularea 46233485176, `f06c2dee`, 2026-11-29)
- rollback: revert la #1434
- depinde: -

## F03 · banda Windows: checkpoint-posix (189 teste, marcaj POSIX cu motiv)
- item: 9
- stare: gata
- ramura: claude/win-checkpoint-posix
- cai: tests/platform_marks.py, 17 fișiere de test (`tests/test_h011_*.py`, `tests/test_h084_diff_*.py`, `tests/test_action_auth_matrix.py`), scripts/finish.py, tests/test_finish_script.py, docs/finish/windows-lane.rules.json, docs/finish/windows-lane.md
- dovada: `python -m pytest tests/test_h011_checkpoint_retention_gc.py tests/test_h011_checkpoint_owner_pipeline.py tests/test_h011_selected_force_restore.py tests/test_h011_terminal_group_checkpoint.py tests/test_h011_checkpoint_maintenance_executor.py tests/test_h011_owned_history_integration.py tests/test_h011_checkpoint_payloads.py tests/test_h011_file_checkpoint_history.py tests/test_h011_checkpoint_operations.py tests/test_h011_preappend_commands.py tests/test_h084_diff_session_command.py tests/test_h011_checkpoint_selection.py tests/test_h011_owner_checkpoint_commands.py tests/test_h011_checkpoint_inventory.py tests/test_action_auth_matrix.py tests/test_g1_managed_review.py tests/test_h011_manual_host_kernel.py tests/test_h084_diff_paths_composed.py tests/test_h084_update_status_composed.py tests/test_skills_api.py -q -p no:cacheprovider`
- dovada: `python -m pytest tests/test_finish_script.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: cele 189 de teste apar ca sărite, nu ca picate; `test (ubuntu-latest)` rămâne verde cu același număr de teste
- rollback: revert la PR-ul feliei
- depinde: F01, F02
- nota: 9 din cele 198 de eșecuri atribuite inițial clasei nu citesc steagul `HISTORY_SUPPORTED` și pică din alt motiv; nu sunt marcate și rămân în bandă. Actualizare 2026-12-01 (#1496): istoricul complet de checkpoint-uri și restaurarea `H011` au fost implementate nativ pe Windows 11 NTFS (`checkpoint_windows_write.py`, `HISTORY_SUPPORTED = True`), activând toate cele 189+ teste pe Windows.

## F04 · banda Windows: video-posix (180 de teste, reparație)
- item: 9
- stare: gata
- ramura: claude/win-video-posix
- cai: agents/core/video_analysis.py, tests/test_h277_video_boundaries.py, tests/test_h277_video_provider_chain.py, project-status.json
- dovada: `python -m pytest tests/test_h277_video_analysis.py tests/test_h277_video_boundaries.py tests/test_h277_video_gemini.py tests/test_h277_openrouter_video.py tests/test_h277_video_empty_retry.py tests/test_h277_video_fallback.py tests/test_h277_video_provider_chain.py tests/test_h277_video_retry.py tests/test_h277_gemini_normalization.py tests/test_h277_vision_normalization.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa dispare din `python scripts/finish.py lane --job <id>`; `test (ubuntu-latest)` verde cu 37377 de teste
- rollback: revert la PR-ul feliei; citirea video din fișier local revine la refuz pe Windows
- depinde: F02
- nota: local pe Windows două teste ale clasei rămân roșii fiindcă `symlink_to` cere un privilegiu pe care mașina ownerului nu îl are (runner-ul CI îl are); schimbul de legătură e acoperit local de testul nou cu joncțiune. Cele 5 eșecuri din `tests/test_g17_hooks.py` atribuite inițial clasei sunt `os.fchmod` și țin de F11.

## F05 · banda Windows: extension-sandbox (84 din 89 de teste, reparație de fixture)
- item: 9
- stare: gata
- ramura: claude/win-extension-sandbox
- cai: testele clasei, codul indicat de triaj; docs/finish/windows-lane.rules.json, docs/finish/windows-lane.md
- dovada: `python -m pytest tests/test_extension_runtime.py tests/test_h566_h571_extension_install.py tests/test_h079_extension_command_inspection.py tests/test_h079_extension_regrant_fences.py tests/test_extension_events.py tests/test_h079_activation_hint_persistence.py tests/test_v50_runtime_pins.py tests/test_h079_required_args_menu.py tests/test_h079_restored_composed.py tests/test_h079_extension_restart_composed.py tests/test_h079_extension_rpc_retirement.py tests/test_h079_required_args_composed.py tests/test_h283_host_notify_and_hint.py tests/test_router_selection_busy.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa dispare din `python scripts/finish.py lane --job <id>`; `test (ubuntu-latest)` rămâne verde cu același număr de teste
- rollback: revert la PR-ul feliei
- depinde: F02
- nota: reparația e doar în teste: înlocuitorul local al sandboxului lipea căi cu backslash într-un literal Python. Cele 5 rămase au alte cauze: două CRLF (F19), una lease (F08), una oprită local la `symlink_to`, una de datagrame în `tests/test_h283_host_notify_and_hint.py`, necercetată.

## F06 · banda Windows: scheduled-scripts-posix (73 teste, marcaj POSIX cu motiv)
- item: 9
- stare: gata
- ramura: claude/win-scheduled-scripts-posix
- cai: agents/core/autonomy/jobs_scripts.py, tests/platform_marks.py, testele clasei, docs/finish/windows-lane.rules.json, docs/finish/windows-lane.md, project-status.json
- dovada: `python -m pytest tests/test_job_scripts.py tests/test_job_monitor.py tests/test_job_gates.py tests/test_job_workdir.py tests/test_h457_unattended_guards.py tests/test_h015_job_operations.py tests/test_h450_schedule_words.py tests/test_job_dispatch.py tests/test_job_first_run.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa dispare din `python scripts/finish.py lane --job <id>`; `test (ubuntu-latest)` verde cu un test în plus (dovada refuzului)
- rollback: revert la PR-ul feliei
- depinde: F02
- nota: marcajul e legat de `SCRIPTS_SUPPORTED`, un steag nou în produs care înlocuiește verificarea directă a numelui platformei, fără schimbare de comportament. Actualizare 2026-12-01 (#1492): scripturile Python programate rulează acum nativ și guvernat pe Windows NTFS (`SCRIPTS_SUPPORTED = True` peste `WindowsHistoryFs`, verificat verde pe `windows-latest` în `run 46605162181`).

## F07 · banda Windows: file-browser-roots (66 de teste, marcaj POSIX cu motiv)
- item: 9
- stare: gata
- ramura: claude/win-file-browser-posix
- cai: tests/platform_marks.py, tests/test_g21_ops_surfaces.py, docs/finish/windows-lane.rules.json, docs/finish/windows-lane.md, project-status.json
- dovada: `python -m pytest tests/test_g21_ops_surfaces.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa dispare din `python scripts/finish.py lane --job <id>`; `test (ubuntu-latest)` verde cu un test în plus (dovada refuzului)
- rollback: revert la PR-ul feliei
- depinde: F02
- nota: marcajul e legat de `file_browser.SUPPORTED`, steagul existent al produsului; niciun cod de produs nu se schimbă. Actualizare 2026-12-01 (#1493): panoul Files din HUD `/v2` funcționează acum nativ pe Windows NTFS (`file_browser_windows.py`, `file_browser.SUPPORTED = True`).

## F08 · banda Windows: selection-leases, lease-ul de selecție (stratul 1 din 2)
- item: 1
- stare: gata
- ramura: claude/win-selection-leases
- cai: agents/core/llm/providers/selection_gates.py, agents/core/llm/providers/selection_lease_windows.py, agents/core/llm/custom_endpoints.py, agents/core/llm/hybrid_router.py, tests/test_selection_gate_private_root.py, tests/private_file_permissions.py, testele care simulau lipsa lease-ului, project-status.json
- dovada: `python -m pytest tests/test_selection_gate_private_root.py tests/test_router_selection_busy.py tests/test_h367_custom_endpoint_store.py tests/test_h361_provider_selection_fence.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: mesajul `signed selection requires safe file leases` dispare; `test (ubuntu-latest)` verde cu două teste în plus
- rollback: revert la PR-ul feliei; Windows revine la „fără lease”, cu setările obișnuite nefencuite
- depinde: F02
- nota: ownerul a văzut și a acceptat la 2026-11-29 regula de „privat” pe Windows; pasul lui e în `docs/OWNER_TASKS.md` (fișierul de blocare creat cu listă de acces protejată, ca în `persistence/private_file.py`; folderul și magazia nu au voie să numească în lista de acces pe nimeni în afară de utilizator, SYSTEM și Administrators). Efect măsurat local: 16 teste trec în plus, niciunul nu pică în plus; 44 se opresc acum la magazia de furnizori (F08b).

## F08b · banda Windows: selection-leases, magazia de pachete de furnizori (stratul 2 din 2)
- item: 1
- stare: gata
- ramura: feat/f08b-win-provider-store
- cai: agents/core/llm/providers/store_windows.py, agents/core/llm/providers/packages.py, agents/core/llm/providers/selection_consent.py, agents/core/llm/providers/credentials.py, agents/core/llm/providers/lifecycle_gates.py, agents/core/llm/providers/candidates.py, agents/core/llm/providers/hook_runtime.py, tests/test_h361_provider_install_service.py, tests/test_provider_store_windows.py, project-status.json
- dovada: `python -m pytest tests/test_h367_custom_endpoint_service.py tests/test_h367_custom_endpoint_runtime.py tests/test_h367_custom_endpoint_credentials.py tests/test_provider_store_windows.py -q -p no:cacheprovider`
- dovada: `python -m pytest tests/test_action_auth_matrix.py -k "provider or custom" -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa `selection-leases` a dispărut din `python scripts/finish.py lane --job 141952227204` (run `46448492710`)
- rollback: revert la #1448
- depinde: F08
- nota: îmbinat în `main` (#1448) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri `selection-leases`).

## F09 · banda Windows: voice-command-fixture (55 teste, reparație)
- item: 9
- stare: gata
- ramura: feat/f09-win-voice-command
- cai: agents/core/voice/local_providers.py, tests/test_h613_piper_command_voice.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_h613_piper_command_voice.py tests/test_h517_voice_revision.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)` verde în rulările `46599805250` și `46605162181`; `test (ubuntu-latest)` verde
- rollback: revert la #1449, #1486
- depinde: F02
- nota: 54 din 55 de teste rezolvate în #1449 (`job 141952227204`), iar ultimul test rămas (`tests/test_h613_piper_command_voice.py::test_generic_writers_refuse_voice_commands` — identificatori `dev`/`ino` unsigned 64-bit ca șir zecimal în `settings_db._voice_command_shape_problem`) a fost închis în #1486 și confirmat 100% verde pe `main` în rulările complete `test (windows-latest)` (`46599805250`, `46605162181`).

## F10 · banda Windows: mem-trim-glibc (54 teste, reparație fixture confstr)
- item: 9
- stare: gata
- ramura: feat/f10-win-mem-trim
- cai: tests/test_h448_mem_trim.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_h448_mem_trim.py tests/test_g21_ops_surfaces.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1455
- depinde: F02
- nota: îmbinat în `main` (#1455) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F11 · banda Windows: os-posix-api (55 teste, defect de produs)
- item: 9
- stare: gata
- ramura: feat/f11-win-os-posix-api
- cai: agents/core/hooks/store.py, agents/core/environments/local_transport.py, agents/cli/nerva.py, agents/cli/session_transcript.py, agents/cli/term_info.py, scripts/venv_ownership.py, tests/platform_marks.py, tests/test_g17_hooks.py, tests/test_cli_session_transcript.py, tests/test_support_bundle.py, tests/test_venv_mutation_guard.py, tests/test_h025_skill_sources_cli.py, tests/test_h235_terminal_info.py, tests/test_g16_channel_media_sms.py, docs/finish/windows-lane.rules.json, docs/finish/windows-lane.md
- dovada: `python -m pytest tests/test_g17_hooks.py tests/test_cli_session_transcript.py tests/test_support_bundle.py tests/test_venv_mutation_guard.py tests/test_h487_consent_claim_revocation.py -q -p no:cacheprovider`
- dovada: `python -m pytest tests/test_action_auth_matrix.py -k "hook" -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1450
- depinde: F02
- nota: îmbinat în `main` (#1450) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F12 · banda Windows: sqlite-int64, partea kanban (35 de teste, defect de produs)
- item: 9
- stare: gata
- ramura: claude/win-sqlite-int64
- cai: agents/core/kanban/child_store.py, tests/test_hermes_kanban_child_store.py, project-status.json
- dovada: `python -m pytest tests/test_hermes_kanban_child_store.py tests/test_hermes_kanban_resume_boundaries.py tests/test_hermes_kanban_child_recovery.py tests/test_hermes_kanban_child_resume.py tests/test_hermes_kanban_child_cleanup.py tests/test_hermes_kanban_child_effects.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: cele 35 de teste kanban nu mai pică cu OverflowError; `test (ubuntu-latest)` verde cu 37375 de teste
- rollback: revert la PR-ul feliei; rândurile vechi rămân valabile, fiindcă identificatorii care încap rămân întregi
- depinde: F02
- nota: eșecul apare numai pe volume ale căror identificatori depășesc 2^63 (runner-ul CI); pe discul C: al ownerului nu se reproduce azi. Celelalte 17 teste ale clasei sunt fixture-uri de checkpoint (`tests/test_h011_checkpoint_inventory.py` și două vecine) care scriu `root_dev`/`root_ino` direct în SQLite; cer aceeași codificare și în cititorul de inventar și rămân pentru F12b.

## F12b · banda Windows: sqlite-int64, restul (21 de teste)
- item: 9
- stare: gata
- ramura: claude/win-sqlite-int64-rest
- cai: agents/core/checkpoint_inventory.py și cititorii vecini ai `root_dev`/`root_ino`, tests/test_h011_checkpoint_inventory.py, tests/test_h011_checkpoint_selection.py, tests/test_h084_diff_command.py
- dovada: `python -m pytest tests/test_h011_checkpoint_inventory.py tests/test_h011_checkpoint_selection.py tests/test_h084_diff_command.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa `sqlite-int64` dispare din `python scripts/finish.py lane --job <id>`
- rollback: revert la PR-ul feliei
- depinde: F12
- nota: măsurat pe main la `0fc3b045` (job 141272447897): F12 a lăsat 5 teste în `tests/test_hermes_kanban_child_cleanup.py` cu aceeași depășire, deci mai e un loc de scriere în kanban; lângă ele, 15 în `test_h011_checkpoint_inventory.py` și 1 în `test_h011_checkpoint_selection.py`.
- nota: toate cele 21 sunt funcții ajutătoare de test care scriau identificatori bruți; produsul kanban era corect. Efect așteptat: 19 din 21, fiindcă două teste de checkpoint pică și local, și pe main, dintr-o a doua cauză necercetată.

## F13 · banda Windows: install-ownership (32 teste, reparație + marcaj POSIX cu motiv)
- item: 9
- stare: gata
- ramura: feat/f13-win-install-ownership
- cai: agents/core/install_identity.py, agents/core/service_status.py, agents/core/host_posture.py, tests/test_h089_service_install_and_exit78.py, tests/test_bootstrap_venv_real_guard.py, tests/test_venv_ownership.py, tests/test_h019_service_status.py, tests/test_h689_install_identity.py, tests/test_h501_host_posture.py, tests/test_uninstall.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_h089_service_install_and_exit78.py tests/test_bootstrap_venv_real_guard.py tests/test_venv_ownership.py tests/test_h019_service_status.py tests/test_h689_install_identity.py tests/test_h501_host_posture.py tests/test_uninstall.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1458
- depinde: F02
- nota: îmbinat în `main` (#1458) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F14 · banda Windows: mode-bits (26 teste, reparație)
- item: 9
- stare: gata
- ramura: feat/f14-win-mode-bits
- cai: agents/core/persistence/private_file.py, agents/core/memory/private_db.py, agents/core/memory/store.py, agents/core/memory/session_index.py, agents/core/workspace/documents.py, agents/cli/repl.py, agents/cli/skill_sources.py, agents/core/extensions/activation_hints.py, agents/core/session_archive.py, scripts/hermes_runtime.py, tests/private_file_permissions.py, tests/test_workspace_documents_api.py, tests/test_session_index_erasure.py, tests/test_h224_terminal_interaction.py, tests/test_h381_egress_ledger_persistence.py, tests/test_hermes_import.py, tests/test_h025_skill_sources_cli.py, tests/test_h079_activation_hints.py, tests/test_h218_archived_chats.py, tests/test_h658_remote_members.py, tests/test_hermes_runtime_distribution.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_workspace_documents_api.py tests/test_session_index_erasure.py tests/test_h224_terminal_interaction.py tests/test_h381_egress_ledger_persistence.py tests/test_hermes_import.py tests/test_h025_skill_sources_cli.py tests/test_h079_activation_hints.py tests/test_h218_archived_chats.py tests/test_h658_remote_members.py tests/test_hermes_adopt_lane.py tests/test_hermes_runtime_distribution.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1459
- depinde: F02
- nota: îmbinat în `main` (#1459) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F15 · banda Windows: subprocess-decode (28 teste, reparație)
- item: 9
- stare: gata
- ramura: feat/f15-win-subprocess-decode
- cai: tests/test_rb2_env_alias_boot.py, tests/test_rb2_review2_fixes.py, tests/test_rb2_review3_fixes.py, tests/test_rb2_review_fixes.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_rb2_env_alias_boot.py tests/test_rb2_review2_fixes.py tests/test_rb2_review3_fixes.py tests/test_rb2_review_fixes.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1452
- depinde: F02
- nota: îmbinat în `main` (#1452) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F16 · banda Windows: container-entrypoint (25 teste, marcaj POSIX cu motiv)
- item: 9
- stare: gata
- ramura: feat/f16-win-container-entrypoint
- cai: tests/test_h573_container_user_and_disabled_service.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_h573_container_user_and_disabled_service.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1457
- depinde: F02
- nota: îmbinat în `main` (#1457) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F17 · banda Windows: gpg-missing (15 teste, triaj, apoi reparație)
- item: 9
- stare: gata
- ramura: feat/f17-win-gpg-missing
- cai: agents/core/hub_update.py, agents/core/hub_update_apply.py, tests/test_h624_update_apply.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_h624_update_apply.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1461
- depinde: F02
- nota: îmbinat în `main` (#1461) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F18 · banda Windows: symlink-detection (12 teste, defect de produs)
- item: 9
- stare: gata
- ramura: feat/f18-win-symlink-detection
- cai: agents/core/channels/media_delivery.py, tests/test_g16_channel_media_sms.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_g16_channel_media_sms.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1451
- depinde: F02
- nota: îmbinat în `main` (#1451) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F19 · banda Windows: crlf (10 teste, reparație)
- item: 9
- stare: gata
- ramura: feat/f19-win-crlf
- cai: .gitattributes, scripts/hermes_runtime_bump.py, tests/test_file_read_lines.py, tests/test_hermes_import.py, tests/test_hermes_runtime_bump.py, tests/test_skills_api.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_file_read_lines.py tests/test_hermes_import.py tests/test_hermes_runtime_bump.py tests/test_skills_api.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1453
- depinde: F02
- nota: îmbinat în `main` (#1453) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F20 · banda Windows: shell-completion (10 teste, marcaj POSIX cu motiv)
- item: 9
- stare: gata
- ramura: feat/f20-win-shell-completion
- cai: tests/test_cli_shell_completion.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_cli_shell_completion.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1456
- depinde: F02
- nota: îmbinat în `main` (#1456) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F21 · banda Windows: ssh-terminal (11 teste, triaj, apoi reparație)
- item: 9
- stare: gata
- ramura: feat/f21-win-ssh-terminal
- cai: agents/core/autonomy/terminal_consent_runtime.py, agents/core/autonomy/action_approvals.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_h487_consent_claim_revocation.py tests/test_h487_approval_groups.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1460
- depinde: F02
- nota: îmbinat în `main` (#1460) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F22 · banda Windows: path-separator (8 teste, reparație)
- item: 9
- stare: gata
- ramura: feat/f22-win-path-separator
- cai: tests/test_file_search.py, tests/test_hermes_adopt_lane.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_file_search.py tests/test_hermes_adopt_lane.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1454
- depinde: F02
- nota: îmbinat în `main` (#1454) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F23 · banda Windows: tool-file-effects (7 teste, triaj, apoi reparație)
- item: 9
- stare: gata
- ramura: feat/f23-win-tool-file-effects
- cai: docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_hermes_kanban_child_effects.py tests/test_hermes_kanban_child_resume.py tests/test_hermes_kanban_child_recovery.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)`: clasa a dispărut din `python scripts/finish.py lane --job 141952227204`
- rollback: revert la #1462
- depinde: F02, F12
- nota: îmbinat în `main` (#1462) și verificat verde pe `windows-latest` (`job 141952227204`, 0 eșecuri).

## F24 · banda Windows: coada lungă (119 teste în 58 de fișiere, triaj)
- item: 9
- stare: gata
- ramura: feat/f24e-win-coada-lunga
- cai: agents/cli/term_info.py, agents/core/archive_safe.py, agents/core/backup.py, agents/core/config_read_errors.py, agents/core/context_refs.py, agents/core/env_alias.py, agents/core/env_provenance.py, agents/core/extensions/submission.py, agents/core/file_tools.py, agents/core/image_generation_runtime.py, agents/core/learning/memory_proposals.py, agents/core/llm/providers/selection_lease_windows.py, agents/core/llm/providers/store_windows.py, agents/core/log_tail.py, agents/core/persistence/private_file.py, agents/core/routers/workspace_ui.py, agents/core/sandbox.py, agents/core/security/website_policy.py, agents/core/session_kernels.py, agents/core/settings_lock.py, agents/core/update_progress.py, agents/core/workspace/extract_process.py, frontend/native-tests/session-search.test.tsx, tests/platform_marks.py, docs/finish/windows-lane.rules.json, docs/finish/windows-lane.md, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_finish_script.py tests/test_archive_snapshot_identity.py tests/test_backup_inplace_restore.py tests/test_h257_config_cli_guards.py tests/test_h283_host_notify_and_hint.py tests/test_h315d_todo_review.py tests/test_h315e_todo_review.py tests/test_h318d_skill_review.py tests/test_exec_cache.py tests/test_h586c_image_review.py tests/test_g5_project_verify.py tests/test_g18_worktrees_delegation.py tests/test_h579_context_refs.py tests/test_subagent_steer.py tests/test_rb2_review2_fixes.py -q -p no:cacheprovider`
- dovada-ci: jobul `test (windows-latest)` trece integral (`run 46599805250`, `run 46605162181`); `test (ubuntu-latest)` și `frontend` verzi pe `main`
- rollback: revert la #1468, #1469, #1470, #1471, #1480, #1486, #1491, #1497
- depinde: F03, F04, F05, F06, F07, F08, F09, F10, F11, F12
- nota: redusă de la 1.424 eșecuri la 0 eșecuri pe `windows-latest` prin F24a–F24e (#1468–#1471, #1480), #1486 și #1491 (terminare instantă de arbore subproces prin Win32 Job Object în `sandbox.py`, rezoluție microsecundă în `memory_proposals.py`, izolare `JARVIS_HOME` în `test_h443_review_loop.py`, închidere SQLite în `test_h465_refine.py`, toleranță `ProactorEventLoop` în `test_workspace_foundation_fixtures.py` și de-flake `session-search.test.tsx`), plus eliminarea cursei NTFS `st_ctime_ns` din `update_progress.py` (#1497). Confirmat 100% verde pe toate cele 6 joburi din `ci.yml` pe `main` în rulările `46599805250` (`204ab76cb`) și `46605162181` (`911ee6ecc`).

## F25 · eliminarea pachetului OSINT
- item: decizie:2026-11-29
- stare: gata
- ramura: feat/f25-remove-osint
- cai: agents/core/osint/, agents/core/routers/osint.py, agents/core/plugins/osint_enrich.py, frontend/src/panels/osint.tsx, tests/test_osint_*.py, agents/core/autonomy_coordinator.py, agents/core/plugin_gate.py, agents/core/plugin_manager.py, agents/core/job_toolsets.py, agents/core/reality_harness.py, agents/core/env_config.py, agents/web/v2 (regenerat cu `npm run build`), project-status.json
- dovada: `python -m pytest tests -q -p no:cacheprovider -k "plugin_gate or plugin_manager or job_toolsets or reality_harness or env_config or route_parity or openapi"`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `frontend`, `openapi-types`
- rollback: revert la #1464; codul rămâne și sub eticheta `archive/pre-removal-2026-11-25`
- depinde: F02
- nota: îmbinat în `main` (#1464) cu `test (ubuntu-latest)`, `hud-v2-build`, `frontend` și `openapi-types` verzi pe `main`. Eticheta de taint `osint` rămâne.

## F26 · eliminarea exportului PSD și a dependenței ag-psd
- item: decizie:2026-11-29
- stare: gata
- ramura: feat/f26-remove-psd-export
- cai: frontend/package.json, frontend/package-lock.json, exportul PSD din frontend/src și testul lui (frontend/src/test/photoshop-document.test.ts), agents/web/v2 (regenerat), docs/FINISH_LINE_STATUS.md (proba itemului 8), docs/OWNER_TASKS.md (secțiunea „Editable Photoshop export”), project-status.json
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `frontend`, `hud-v2-build`, `lockfile-drift`
- rollback: revert la #1465
- depinde: F25
- nota: îmbinat în `main` (#1465) cu `frontend`, `hud-v2-build` și `lockfile-drift` verzi. Înlocuitorul e repo-ul privat `andrei649/nerva-craft-connector`, care nu se atinge de aici.

## F27 · itemul 1: tot ce se poate fără owner
- item: 1
- stare: gata
- ramura: feat/f27-item1-owner-steps
- cai: docs/OWNER_TASKS.md, docs/FINISH_LINE_STATUS.md
- dovada: `python -m pytest tests/test_chatgpt_plan_chat.py tests/test_chatgpt_plan_routing_http.py tests/test_chat_cloud_history.py tests/test_h380_provider_probe.py -q -p no:cacheprovider`
- rollback: revert la #1466
- depinde: F08b
- nota: îmbinat în `main` (#1466), completat ulterior cu helperul `nerva doctor --fix-acl` (#1481).

## F28 · itemul 8: tot ce se poate fără owner
- item: 8
- stare: gata
- ramura: feat/f28-item8-owner-steps
- cai: docs/OWNER_TASKS.md, docs/FINISH_LINE_STATUS.md, docs/professional-tool-smoke.md, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_blender_export.py tests/test_finish_line_professional_tools.py -q -p no:cacheprovider`
- rollback: revert la #1472
- depinde: F26
- nota: îmbinat în `main` (#1472), completat cu bridge-urile MCP locale read-only pentru Blender și Godot (#1482).

## F29 · curățenia de worktree-uri locale
- item: igiena
- stare: blocat-owner
- ramura: -
- cai: niciuna în depozit (doar `.claude/worktrees`, `.worktrees`, `Temp/opencode` pe mașina ownerului)
- dovada: `git worktree list --porcelain`
- rollback: ramurile rămân; un worktree șters se recreează cu `git worktree add`
- depinde: -
- nota: întâi lista (ramură, îmbinată sau nu, modificări necomise); se șterge numai după confirmarea ownerului.
- nota: 2026-11-29: ownerul a confirmat și au fost șterse cele 31 de worktree-uri îmbinate, curate și fără fișiere locale (ramurile au rămas). Rămân 70 în afara checkout-ului principal; fiecare alt lot cere o nouă confirmare.

## F30 · AGENTS.md: campania Hermes locală e depășită
- item: igiena
- stare: gata
- ramura: claude/agents-finish-line
- cai: AGENTS.md
- dovada: `python scripts/selfdev_policy.py validate`
- rollback: revert la PR
- depinde: F01
- nota: cale protejată; textul nou se scrie numai după acordul ownerului asupra propunerii.
- nota: 2026-11-29: ownerul a aprobat textul; scris în PR #1440.

## F31 · test instabil pe ubuntu: aprobarea prin Telegram expiră
- item: 9
- stare: gata
- ramura: feat/f31-flaky-h487-consent-timeout
- cai: tests/test_h487_telegram_consent_integration.py, docs/finish/QUEUE.md
- dovada: `python -m pytest tests/test_h487_telegram_consent_integration.py -q -p no:cacheprovider`
- dovada-ci: `test (ubuntu-latest)` verde pe main de zece ori la rând fără reluare
- rollback: revert la #1463
- depinde: -
- nota: îmbinat în `main` (#1463); peste 15 rulări consecutive ale `test (ubuntu-latest)` pe `main` și pe PR-urile #1464–#1484 au trecut fără niciun eșec pe `test_h487_telegram_consent_integration.py`.

## F32 · graful de cod în fluxul de lucru
- item: igiena
- stare: gata
- ramura: claude/graph-integration
- cai: AGENTS.md, scripts/finish.py, tests/test_finish_script.py, docs/ai_graph.json, docs/AI_MAP.md, docs/AI_MAP_CLOUD.md, project-status.json
- dovada: `python -m pytest tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python scripts/finish.py tests-for agents/core/video_analysis.py`
- rollback: revert la PR-ul feliei
- depinde: -
- nota: cerut de owner la 2026-11-29, peste PR #1444, și extins la 2026-12-01 în #1488: `finish.py tests-for` și `ai_graph.py impact` parcurg acum tranzitiv apelurile pe 2 salturi (`--depth 2`, excluzând mega-hub-urile `agents/web.py` și `orchestrator.py`) plus fallback rapid după stem pentru module nou create, iar `python scripts/ai_graph.py verify-fast [--strict]` detectează în sub 50 ms orice derivă structurală față de `docs/ai_graph.json`.

## F33 · atelierul vizual Beyond-Chat (/v2/workshop), integrarea Hermes și închiderea backlog-ului construibil
- item: igiena
- stare: gata
- ramura: feat/g3-visual-workshop-workbench
- cai: agents/core/workshop_studio.py, agents/core/routers/workshop_studio.py, frontend/src/pages/WorkshopPage.tsx, frontend/src/workshop-studio, agents/core/file_tools.py, agents/core/memory/store.py, agents/core/memory/fusion.py, agents/core/context_refs.py, agents/core/autonomy/run_barriers.py, agents/core/autonomy/company_runtime.py, agents/core/ingestion/ontology.py, agents/core/knowledge_packs.py, agents/core/prompt_builder.py, BACKLOG.md, docs/FAQ.md, docs/AI_MAP.md, project-status.json
- dovada: `python -m pytest tests/test_workshop_studio.py tests/test_g2_hermes_and_backlog_backend.py -q -p no:cacheprovider`
- dovada: `python scripts/ai_graph.py verify-fast --strict`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` verzi pe PR-urile #1499, #1500, #1506 și #1507
- rollback: revert la #1499, #1500, #1506, #1507
- depinde: F32
- nota: îmbinat în `main` prin PR-urile #1499 (`c0de8c45b`), #1500 (`bfbe41908`), #1506 (`504d218da`) și #1507 (`5d782cd40`); toate taskurile construibile din `BACKLOG.md` sunt închise și contoarele sunt sincronizate (`37,425` backend, `5,029` frontend, `535` mobile, `952` rute HTTP).

## F34 · main verde: reparația celor 4 regresii Windows post-Workshop și finish.py logs (WP-01)
- item: 9
- stare: gata
- ramura: fix/wp01-windows-ci-and-finish-logs
- cai: apps/jarvis-os/vault_fs.py, apps/jarvis-os/local_map.py, agents/core/workshop_studio.py, scripts/finish.py, tests/test_jarvis_os_local_map.py, tests/test_pending_input_web.py, tests/test_workshop_studio.py, tests/test_h277_nous_runtime_invariants.py, tests/test_finish_script.py, docs/finish/QUEUE.md, project-status.json
- dovada: `python -m pytest tests/test_jarvis_os_local_map.py tests/test_pending_input_web.py tests/test_workshop_studio.py tests/test_h277_nous_runtime_invariants.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `test (windows-latest)`, `hud-v2-build`, `in-sync` verzi pe `main` (PR #1511, `ab59b204`, rularea `47499117513`: toate cele 6 joburi `ci.yml` finalizate cu succes)
- rollback: revert la #1511
- depinde: F33
- nota: îmbinat în `main` în PR #1511 (`ab59b204`) împreună cu actualizările de dependențe #1501–#1505; rularea `47499117513` pe `main` a trecut 100% pe verde toate cele 6 joburi `ci.yml` (`frontend`, `sandbox-isolation`, `openapi-types`, `hud-v2-build`, `test (ubuntu-latest)`, `test (windows-latest)`), închizând WP-01.

## F35 · capabilitățile Nerva din WP-18, diagnosticarea L8177 și sincronizarea foii de parcurs
- item: igiena
- stare: gata
- ramura: feat/wp18-local-cache-workshop-and-roadmap-sync
- cai: agents/core/mcp/client.py, agents/core/routers/mcp.py, agents/core/writeback_connectors.py, agents/core/writeback.py, agents/core/checkpoint.py, agents/core/session_import.py, agents/core/routers/sessions.py, agents/core/skills/procedure_revision.py, agents/core/autonomy/queue.py, agents/core/subagents.py, agents/core/observability/reality_harness.py, agents/core/llm/tool_dialects.py, agents/core/turn_usage.py, frontend/src/pages/WorkshopPage.tsx, docs/WORKSHOP_ROADMAP.md, docs/FINISH_LINE_STATUS.md, docs/finish/QUEUE.md, BACKLOG.md, project-status.json
- dovada: `python -m pytest tests/test_mcp_consent_and_spend.py tests/test_writeback_connectors.py tests/test_session_transcript.py tests/test_session_transfer_cli.py tests/test_owner_procedure_revision.py tests/test_subagent_resume_and_capability_diag.py tests/test_local_cache_usage.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python scripts/ai_graph.py verify-fast --strict`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` verzi pe PR-urile #1512, #1513 și #1514
- rollback: revert la #1512, #1513, #1514
- depinde: F34
- nota: livrează pe `main` toate extensiile construibile Nerva identificate în WP-18 și recenziile Hermes din 2–4 decembrie (#1512 `e0818f27`: durată de consimțământ MCP `once`/`session`, plafon de cheltuieli per chat, mânere multi-cont `connector:account_id` și rutare întârziată la origine; #1513 `c916dd86`: proveniență `archive_origin`, atașare `project_id` și căutare înainte de deschidere la transferul de chat, linie de revizie/surse/dependințe separabile pentru proceduri, continuare cu o singură revendicare a sub-agenților `lost` și raportarea explicită `ref` în `reality_harness`; #1514 `deca00b4`: raportarea `cache_hit` pentru LM Studio/Ollama, link `Skip to board` în `/v2/workshop` și reconcilierea `WORKSHOP_ROADMAP.md` / `BACKLOG.md`).

## F36 · pachet OOXML determinist, normalizare OCR română, izolarea skills/souls pe profil, canalul de update al instalării și owner-join în Kanban
- item: igiena
- stare: gata
- ramura: feat/wp18-profile-isolation-update-channel-and-owner-join
- cai: agents/core/office_export.py, agents/core/workspace/extract.py, agents/core/paths.py, agents/core/hub_update.py, agents/core/kanban/upstream/kanban_db.py, agents/core/kanban/dashboard_api.py, frontend/src/panels/kanban/types.ts, frontend/src/panels/kanban/drawer.tsx, tests/test_office_edit.py, tests/test_workspace_ocr.py, tests/test_wp18_profile_update_and_kanban_join.py, frontend/src/kanban-drawer.test.tsx, mobile/PARITY.md, docs/WORKSHOP_ROADMAP.md, docs/finish/QUEUE.md, BACKLOG.md, project-status.json
- dovada: `python -m pytest tests/test_office_edit.py tests/test_workspace_ocr.py tests/test_wp18_profile_update_and_kanban_join.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python scripts/ai_graph.py verify-fast --strict`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` verzi pe PR-urile #1515 și #1516
- rollback: revert la #1515, #1516
- depinde: F35
- nota: elimină cursa de 2 secunde din antetul DOS `ZipInfo.date_time` la rescrierea pachetelor OOXML (cauza singurului eșec `test_xlsx_explicit_safe_formula_edit_preserves_other_native_parts` din rularea Windows `47507119146`), normalizează sedilele legacy `Ş/ş/Ţ/ţ` la virgula românească `Ș/ș/Ț/ț` în OCR-ul Tesseract/WinRT pentru limba română (`NWS-10`), izolează `skills/` și `souls/` per `JARVIS_PROFILE` sub `data_root` (incluse automat în backupul profilului), expune canalul de update la nivel de instalare și starea `last_fetch` (`interrupted` / `ok`) persistată în `.git/nerva-update-fetch.json` între profiluri și reporniri, și marchează explicit intervenția ownerului (`execution_mode="owner_joined"`) pe taskurile Kanban blocate în `needs_input`.

## F37 · main verde: poartă deterministă în test_recall_gate.py și extinderea previzualizării notițelor de ședință în Atelier
- item: 9
- stare: gata
- ramura: fix/recall-gate-determinism-and-meeting-preview
- cai: agents/core/autonomy/transcript_watcher.py, tests/test_recall_gate.py, tests/test_h12_25_transcript.py, mobile/PARITY.md, docs/WORKSHOP_ROADMAP.md, docs/finish/QUEUE.md, BACKLOG.md, project-status.json
- dovada: `python -m pytest tests/test_recall_gate.py tests/test_h12_25_transcript.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python scripts/ai_graph.py verify-fast --strict`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` verzi pe PR #1517
- rollback: revert la #1517
- depinde: F36
- nota: elimină cursa pe ceas `assert time.monotonic() - started < 0.3` și partajarea directorului de sesiuni din `tests/test_recall_gate.py::test_a_slow_turn_embedding_never_blocks_the_turn` (singurul eșec din rularea `test (ubuntu-latest)` `47528128804` / job `145699129357` pe `main`), folosind o barieră `threading.Event` și `JARVIS_HOME` izolat per test, și extinde `preview_meeting` (`POST /api/workshop/transcript/preview`) pentru vorbitori formatați Markdown/cu marcaje de timp `(hh:mm)` / `[Name]`, nume complete din două cuvinte și formulări românești fără diacritice sau cu sedilă (`o sa`, `urmeaza sa`, `s-a stabilit`, `hotarat:`, `ma ocup eu de`, `preiau eu`).

## F38 · banda Windows: trezirea prematură a ferestrei de batching Telegram și single-flight pentru website_policy pe SQLite mode=ro
- item: 9
- stare: gata
- ramura: fix/windows-batch-sleep-and-website-policy-concurrency
- cai: agents/core/channels/telegram.py, agents/core/security/website_policy.py, agents/core/settings_db.py, agents/core/config_read_errors.py, tests/test_h117_message_batching.py, tests/test_h492_website_policy.py, docs/FINISH_LINE_STATUS.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `python -m pytest tests/test_h117_message_batching.py tests/test_h492_website_policy.py tests/test_hermes_adopt_lane.py tests/test_config_recovery_h256.py tests/test_h153c_webhook_sends.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python scripts/ai_graph.py verify-fast --strict`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` verzi pe PR #1518
- rollback: revert la #1518
- depinde: F37
- nota: elimină singurele două defecte de concurență/ceas observate în cele trei rulări complete `test (windows-latest)` de pe `main` (`145722322092` pe `651dd6b2`, `145699129469` pe `6f980840` și `145691534265` pe `4737b22f`, după ce #1515 a eliminat complet cursa OOXML `ZipInfo.date_time` în toate cele trei rulări): (1) în `TelegramChannel._poll_loop()`, înlocuiește singurul `await asyncio.sleep(wait)` cu o buclă monotonă pe `self._batch.wait()`, astfel încât trezirea cu 1–15 ms mai devreme a `ProactorEventLoop` pe Windows să nu consume poll-ul gol înainte de expirarea ferestrei `Coalescer` și să nu lipească mesajul următor (`test_a_message_after_the_window_is_its_own_turn`); (2) adaugă `_refresh_lock` + `_cache_epoch` single-flight în `website_policy._owner_rules()`, un timeout mărginit `timeout=0.25` pe conexiunea `sqlite3.connect(...?mode=ro)` din `settings_db.read_setting(..., readonly=True)` și omiterea carantinei `.corrupt.*` în `config_read_errors.report_unreadable()` pentru blocările tranzitorii `SQLITE_BUSY`/`locked`, eliminând eșecul `PolicyBlock: egress_blocked` din `test_many_concurrent_searches_do_not_starve_the_default_executor` fără a slăbi comportamentul fail-closed; confirmat 100% verde pe toate cele 6 joburi `ci.yml` în rularea `47565233525` pe `f1938db2`.

## F39 · Workspace OCR: retururi cu minus Unicode, antete Cant./Buc., reduceri întregi, recuperare SKU/descrieri pe 3+ linii, subsoluri Subtotal/TVA/Total și izolare proces pentru XLSX/PPTX
- item: 7
- stare: gata
- ramura: feat/f39-workspace-invoice-ocr-and-ooxml-containment
- cai: agents/core/workspace/extract.py, tests/test_workspace_extraction_process.py, tests/test_workspace_ocr.py, tests/test_workspace_windows_ocr_job.py, docs/FINISH_LINE_STATUS.md, docs/finish/QUEUE.md, BACKLOG.md, docs/ai_graph.json, project-status.json
- dovada: `python -m pytest tests/test_workspace_extraction_process.py tests/test_workspace_ocr.py tests/test_workspace_windows_ocr_job.py tests/test_workspace_documents_extract.py tests/test_workspace_documents_ooxml_bounds.py tests/test_pptx_export_and_workspace.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python scripts/ai_graph.py verify-fast --strict`
- dovada: `python scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` verzi pe PR #1519
- rollback: revert la #1519
- depinde: F38
- nota: închide toate limitările de extracție OCR din tabelele de facturi/comenzi documentate în încercările din 2–4 decembrie (`NWS-10` / `2026-12-02-workshop-comparison.md`): recunoaște semnele minus Unicode (`−` `U+2212`) și en-dash (`–` `U+2013`) pe cantități și sume negative de retur în Tesseract și WinRT, acceptă antetele abreviate `Cant.`, `Cant`, `Buc.`, `Buc`, `Qty.`, validează reducerile întregi (`0`, `4`) doar când verificarea aritmetică a rândului se închide (fără a masca separatoarele zecimale citite greșit ca `4100`), menține alinierea tabelelor cu ≥2 coduri SKU lipsă când rămân ≥2 rânduri ancoră și recuperează codurile din coloana 0 când ambele scări auxiliare WinRT coincid, înlănțuie descrierile înfășurate pe 3–4 linii, confirmă totalul tipărit și sub subsoluri multi-rând (`Subtotal` + `TVA` + `Total`) și extinde izolarea `NERVA_WORKSPACE_KILLABLE_EXTRACTION=1` (`extract_in_child`) la `.xlsx` și `.pptx`.

## F40 · reîmprospătare imediată setări runtime, raport privat `/debug` pe Windows NTFS, persistență `error_reason` în Workspace și căutare completă în sesiunile nedeschise
- item: igiena
- stare: gata
- ramura: feat/f40-settings-refresh-win-debug-ws-error-reason-and-seed-search
- cai: agents/core/autonomy/mode.py, agents/core/diagnostic_commands.py, agents/core/routers/sessions.py, agents/core/routers/workspace_chat.py, agents/core/workspace/db.py, frontend/src/workspace/api/types.ts, frontend/src/workspace/pages/assistant/ChatPane.tsx, frontend/src/workspace/pages/assistant/MessageItem.tsx, frontend/src/workspace/pages/assistant/assistant.test.tsx, agents/web/workspace, tests/test_admin_settings_mutations.py, tests/test_h084_debug_command.py, tests/test_session_transcript.py, tests/test_workspace_assistant_api.py, mobile/PARITY.md, docs/FINISH_LINE_STATUS.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `python3 -m pytest tests/test_admin_settings_mutations.py tests/test_h484_approval_mode.py tests/test_h084_debug_command.py tests/test_support_bundle.py tests/test_workspace_assistant_api.py tests/test_workspace_assistant_sse.py tests/test_workspace_assistant_review.py tests/test_workspace_foundation_db.py tests/test_session_transcript.py tests/test_session_search.py tests/test_session_search_index.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1520
- rollback: revert la #1520
- depinde: F39
- nota: apelează `orch.load_runtime_settings()` imediat în `locked_settings_write()` înainte de ticul watcherului de 15 s (eliminând fereastra de latență de pe mutațiile `/admin/settings`, `/admin/knobs` și `/admin/settings/defaults`), ridică comanda `/debug` (`H084`) la suport nativ Windows 11 NTFS cu verificarea punctelor de reparse, pining pe director fără `FILE_SHARE_DELETE`, DACL SDDL privat deținut de SID-ul curent și curățarea mânerelor la eșec de `os.fsync`, adaugă coloana `error_reason` (`_SCHEMA_V8`) pe mesajele din Nerva Workspace astfel încât reîncărcarea unei conversații păstrează explicația specifică a eșecului de model/politică (`thinking_exhausted`, `no_local_model`, `data_policy_unacknowledged`), și elimină trunchierea prematură `LIMIT` + duplicatele din `_seed_search_candidates()` pentru `POST /sessions/search` peste >200 de semințe SQLite nedeschise.

## F41 · cablare HTTP/HUD pentru WriteBack multi-account/return_to, rute consimțământ runtime MCP și adaptoare Nerva pentru panoul Kanban
- item: 8
- stare: gata
- ramura: feat/f41-writeback-mcp-consent-and-kanban-adapters
- cai: agents/core/archive_safe.py, agents/core/kanban/dashboard_api.py, agents/core/kanban/dispatcher.py, agents/core/routers/integrations.py, agents/core/routers/mcp.py, frontend/src/api/schema.gen.ts, frontend/src/panels/mcp.tsx, frontend/src/panels/mcp.test.tsx, frontend/src/panels/writeback-digest.tsx, frontend/src/panels/writeback-digest.test.tsx, agents/web/v2, tests/_snapshots/openapi_surface.json, tests/_snapshots/route_auth.json, tests/_snapshots/route_surface.json, tests/test_f41_writeback_mcp_and_kanban_adapters.py, tests/test_hermes_kanban_dashboard.py, docs/test-manual/14-api-surface-sweep.md, mobile/PARITY.md, BACKLOG.md, docs/FINISH_LINE_STATUS.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `python3 -m pytest tests/test_f41_writeback_mcp_and_kanban_adapters.py tests/test_hermes_kanban_dashboard.py tests/test_archive_safe.py tests/test_route_parity_guard.py tests/test_openapi_parity_guard.py tests/test_hud_v2_parity.py tests/test_api_sweep_current.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1521
- rollback: revert la #1521
- depinde: F40
- nota: finalizează cablarea HTTP/HUD pentru capabilitățile `WP-18` și elimină stub-urile HTTP 503 din `agents/core/kanban/dashboard_api.py`: propagă `account_id` și `return_to` (`client_id`, `session_id`) prin `POST /api/integrations/writeback` și `WritebackDigestPanel`, expune `require_tool_consent`, `max_chat_spend_usd`, `tool_costs` și rutele `POST/DELETE /api/admin/mcp/{name}/consent` cu butoane `Allow once` / `Allow session` / `Revoke` în `McpPanel`, și implementează adaptoarele Nerva izolate pe `require_scoped_path` + `archive_safe` pentru export/import de board Kanban (`POST /api/kanban/boards/{slug}/export`, `POST /api/kanban/boards/import` cu parcarea taskurilor `running` în `blocked`), invalidarea atomică a descendenților la redeschiderea unui părinte finalizat, previzualizarea read-only `POST /api/kanban/dispatch?dry_run=true` și rutele `/api/kanban/config`, `/api/kanban/orchestration` și `/api/kanban/model-options`.

## F42 · Visual Workshop: parser Mermaid extins, diff/rollback accesibil și aliniere Ledger/a11y în HUD v2
- item: 9
- stare: gata
- ramura: feat/f42-workshop-mermaid-diff-and-hud-a11y
- cai: frontend/src/workshop-studio/SvgDiagramRenderer.tsx, frontend/src/workshop-studio/VersionDiffView.tsx, frontend/src/workshop-studio/strings.ts, frontend/src/pages/WorkshopPage.css, frontend/src/frame/kit/index.ts, frontend/src/pages/WorkOverview.tsx, frontend/src/pages/TrustOverview.tsx, frontend/src/pages/pages.css, frontend/src/home/Home.tsx, frontend/src/home/home.css, frontend/src/panels/jobs.tsx, frontend/src/frame/Masthead.tsx, frontend/src/desktop.tsx, frontend/src/test/svg-diagram-renderer.test.tsx, frontend/src/test/workshop-studio.test.tsx, frontend/src/test/desktop.test.tsx, frontend/src/frame/Masthead.test.tsx, frontend/src/frame/ledger-app.test.tsx, frontend/src/test/language-menu.test.tsx, agents/web/v2, agents/web/workspace, docs/design/HUD_V2_REMAINING.md, docs/WORKSHOP_ROADMAP.md, docs/FINISH_LINE_STATUS.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `npm --prefix frontend run typecheck`
- dovada: `npm --prefix frontend run typecheck:e2e`
- dovada: `python3 -m pytest tests/test_hud_v2_parity.py tests/test_design_manifest.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1522
- rollback: revert la #1522
- depinde: F41
- nota: extinde `SvgDiagramRenderer` pentru muchii Mermaid înlănțuite (`A --> B -.->|retry| C ==> D`), etichete între ghilimele cu paranteze, containere `subgraph … end`, săgeți punctate/îngroșate, romburi `<polygon>` și culori sanitizate `style`/`classDef`/`:::<class>` cu `aria-label` localizat; afișează ținta nedistructivă de rollback în `VersionDiffView` (`Restoring v1 creates v3` / `Restaurarea v1 creează v3`), adaugă `tabIndex={0}` și etichete ARIA românești pe regiunea diff și pe câmpurile comentariilor și elimină literalii hex de rezervă din `WorkshopPage.css`; re-exportă `useCutTitles`, `CUT_TITLE_ATTRIBUTE`, `useHeadRow` și `HEAD_ROW_PROPERTY` din `frame/kit`, aliniază capetele registrelor din `WorkOverview` prin `useHeadRow` și coloana termenilor `.n-stopsheet` din `TrustOverview` la `--n-term-max`, aliniază `.n-home__more` la `--n-register-pad` și localizează bannerul `Galaxia Nerva` în `Home`, adaugă roluri `region`/`group` pe containerele etichetate din `JobsPanel`, aliniază etichetele radio `EN | RO` din `Masthead` și mânerul de mutare din `desktop.tsx` la WCAG 2.5.3 (label-in-name), elimină prefixul gol `": "` pentru compozitoare nedenumite și localizează titlul notificării native de decizie.

## F43 · avize lockfile rădăcină/Cargo, întărire securitate + `/api/local-map` EN/RO + export în Nerva Galaxy și izolare skill-uri incluse
- item: igiena
- stare: gata
- ramura: feat/f43-lockfiles-galaxy-hardening-and-skills
- cai: package.json, package-lock.json, desktop/src-tauri/Cargo.lock, agents/core/skills/loader.py, apps/jarvis-os/server.py, apps/jarvis-os/export_for_windows.py, apps/jarvis-os/public/js/local-map.js, skills/pm/main.py, skills/system_monitor/main.py, tests/frontend/jarvis-os-local-map.test.js, tests/test_f43_galaxy_hardening_export_and_skills.py, docs/OWNER_TASKS.md, mobile/PARITY.md, docs/FINISH_LINE_STATUS.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `npm audit`
- dovada: `python3 -m pytest tests/test_f43_galaxy_hardening_export_and_skills.py tests/test_archive_safe.py tests/test_jarvis_os_consent.py tests/test_jarvis_os_ollama_privacy.py tests/test_jarvis_os_router.py tests/test_jarvis_os_local_view.py tests/test_jarvis_os_vault_privacy.py tests/test_jarvis_os_workshop_projects.py tests/test_pm.py tests/test_system_monitor.py tests/test_g22_desktop_shell.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1523
- rollback: revert la #1523
- depinde: F42
- nota: elimină cele două vulnerabilități din `package-lock.json` rădăcină (`cross-spawn` `^7.1.1` critical + `minimatch` `^11.0.10` low -> `npm audit` cu `0` vulnerabilități) și actualizează `cookie` `0.18.2 -> 0.18.3` (`GHSA-8wcq-xq25-7fhm`) în `desktop/src-tauri/Cargo.lock`; întărește serverul standalone `apps/jarvis-os/server.py` (scriere atomică privată `0o600`/SDDL pentru `CONFIG_PATH` prin `vault_index._private_file`, validare prealabilă `openrouterUrl` și `elevenlabsVoiceId`, apeluri externe fără redirect prin `_model_opener()`, limitare `Content-Length` în `_read_json` cu HTTP 413/400 și rute standalone `GET/POST /api/local-map` + `/?view=local`), adaugă localizare completă EN/RO read-only în `apps/jarvis-os/public/js/local-map.js` fără scrieri în `localStorage`, repară `apps/jarvis-os/export_for_windows.py` (includere `local_map.py` și `vault_index.py` + parcurgere `VaultFs` fără symlink-uri/`*.local.md`/`config.json`) și izolează `skills/pm/main.py` sub `JARVIS_HOME` (`0o600`) și `skills/system_monitor/main.py` pe `shlex.split` cu `shell=False`.

## F44 · paritate CLI `nerva kanban` pentru `boards export`/`import` și `dispatch --dry-run` + rebranding indicii CLI Nerva
- item: 8
- stare: gata
- ramura: feat/f44-kanban-cli-transfer-and-rebrand
- cai: agents/core/kanban/transfer.py, agents/core/kanban/dashboard_api.py, agents/core/kanban/cli.py, agents/core/kanban/cli_parser.py, agents/core/kanban/cli_upstream/boards.py, agents/core/kanban/cli_upstream/handlers.py, agents/core/kanban/tools.py, agents/core/kanban/upstream/kanban_db.py, agents/core/kanban/upstream/kanban_diagnostics.py, tests/test_f44_kanban_cli_transfer_and_rebrand.py, mobile/PARITY.md, docs/FINISH_LINE_STATUS.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `python3 -m pytest tests/test_f44_kanban_cli_transfer_and_rebrand.py tests/test_f41_writeback_mcp_and_kanban_adapters.py tests/test_hermes_kanban_cli.py tests/test_hermes_kanban_dashboard.py tests/test_hermes_kanban_surfaces_wiring.py tests/test_hermes_kanban_tools_port.py tests/test_archive_safe.py tests/test_route_inhandler_guards.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1524
- rollback: revert la #1524
- depinde: F43
- nota: extrage modulul partajat `agents/core/kanban/transfer.py` izolat pe `require_scoped_path` + `archive_safe` (fără `import tarfile` în afara `archive_safe.py`) pentru export/import de board Kanban atât prin HTTP (`dashboard_api.py`, cu `409` pe coliziune de slug), cât și prin CLI (`nerva kanban boards export` și `nerva kanban boards import`, cu redenumire automată `<slug>-<n>` la coliziune, parcarea taskurilor `running` în `blocked`/`needs_input`, închiderea rulărilor deschise și repoziționarea `task_attachments.stored_path`), activează `nerva kanban dispatch --dry-run` (text și `--json`) prin `dispatcher.preview_board()` fără mutații în DB sau coadă, și aliniază toate indiciile CLI și diagnosticele Kanban la comenzile `nerva kanban` / `nerva project`.

## F45 · localizare română Kanban în HUD, izolare checkout Windows + meniu tavă RO/EN în desktop Tauri și închidere completă ARIA 1.2 / WCAG 2.5.3 în HUD v2
- item: 9
- stare: gata
- ramura: feat/f45-kanban-locale-desktop-containment-and-hud-a11y
- cai: desktop/README.md, desktop/src-tauri/src/hub.rs, desktop/src-tauri/src/hub_policy.rs, desktop/src-tauri/src/indicator.rs, desktop/src-tauri/src/main.rs, desktop/src-tauri/src/notify.rs, frontend/src/agent-roster.tsx, frontend/src/app.tsx, frontend/src/composer-board-result.tsx, frontend/src/composer-skills.tsx, frontend/src/desktop.tsx, frontend/src/gap.tsx, frontend/src/listening.ts, frontend/src/mic-leases.tsx, frontend/src/modes.tsx, frontend/src/operator-panel.tsx, frontend/src/owner-sign-in.tsx, frontend/src/panel-kit.tsx, frontend/src/panels/extension-inspection.tsx, frontend/src/panels/files.tsx, frontend/src/panels/kanban/KanbanView.tsx, frontend/src/panels/kanban/board-switcher.tsx, frontend/src/panels/kanban/board.tsx, frontend/src/panels/kanban/drawer.tsx, frontend/src/panels/kanban/i18n.ts, frontend/src/panels/kanban/kanban.css, frontend/src/panels/long-term-memory.tsx, frontend/src/panels/memory-graph-dialogs.tsx, frontend/src/panels/memory-graph.tsx, frontend/src/panels/memory-neighborhood.tsx, frontend/src/panels/permissions.tsx, frontend/src/panels/provider-packages.tsx, frontend/src/panels/provider-quota.tsx, frontend/src/panels/room-peers.tsx, frontend/src/panels/session-usage.tsx, frontend/src/panels/sessions.tsx, frontend/src/panels/support-voice.test.tsx, frontend/src/panels/support-voice.tsx, frontend/src/panels/system-update.tsx, frontend/src/pointer.tsx, frontend/src/shortcuts-panel.tsx, frontend/src/styles.css, frontend/src/test/desktop-listening.test.ts, frontend/src/test/f45-kanban-locale-and-a11y.test.tsx, frontend/src/test/sessions-filters.test.tsx, frontend/src/theme/CONTRACT.md, frontend/src/turn-outcome.tsx, frontend/src/workshop-studio/OfficeFileEditor.tsx, frontend/src/workshop-studio/WorkshopCalculator.tsx, tests/platform_marks.py, tests/test_g22_desktop_shell.py, tests/test_h222_listening.py, agents/web/v2, agents/web/workspace, docs/design/HUD_V2_REMAINING.md, docs/FINISH_LINE_STATUS.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `npm --prefix frontend run typecheck`
- dovada: `npm --prefix frontend run typecheck:e2e`
- dovada: `python3 -m pytest tests/test_g22_desktop_shell.py tests/test_h222_listening.py tests/test_hud_v2_parity.py tests/test_design_manifest.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1525
- rollback: revert la #1525
- depinde: F44
- nota: adaugă pachetul complet de localizare română `KANBAN_LOCALES.ro` în `frontend/src/panels/kanban/i18n.ts` cu comutare live din `AppearanceContext`, rebranding Nerva pentru toate pachetele de limbă și încadrare `--n-panel-top` / `--n-field-bg` în `kanban.css`; aplică verificarea `check_launch_containment` și pe checkout-urile Windows (`.venv\Scripts`, refuzând symlink-uri și joncțiuni NTFS care ies din checkout) și localizează dinamic EN/RO meniul tăvii, indicatorul de ascultare și titlul/butonul notificărilor native în shell-ul desktop Tauri (`indicator.rs`, `notify.rs`, `main.rs`, `desktop.tsx`, `listening.ts`, `desktop/README.md`); închide toate constatările rămase de accesibilitate din `docs/design/HUD_V2_REMAINING.md` și `CONTRACT.md` §8b (`0` containere `<div|span aria-label>` fără rol explicit ARIA 1.2 în `frontend/src/`, toate glifele simbol din butoane marcate cu `<span aria-hidden="true">`, toate butoanele cu text vizibil aliniate la WCAG 2.5.3 și aliniere `12px` în fereastra plutitoare `.desktop-floating`).

## F46 · de-flake reality harness (`L8177`), izolare `data_path` pentru store-urile `Orchestrator` și configurare `pytest-asyncio` loop scope
- item: 9
- stare: gata
- ramura: feat/f46-reality-deflake-store-isolation-and-pytest-loop
- cai: pytest.ini, agents/core/observability/ambient_reality.py, agents/core/orchestrator.py, tests/test_h33_ambient_reality.py, tests/test_reality_evidence.py, tests/test_reality_harness.py, BACKLOG.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `python3 -m pytest tests/test_h33_ambient_reality.py tests/test_reality_evidence.py tests/test_reality_harness.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1526
- rollback: revert la #1526
- depinde: F45
- nota: elimină avertismentul global `PytestDeprecationWarning` (`asyncio_default_fixture_loop_scope = function` în `pytest.ini`) și închide cele trei cauze ale flake-ului `131/136` din `BACKLOG.md` `L8177`: adaugă backoff asincron mărginit (`0.05s * retries`, până la 4 reîncercări) între remăsurările de latență din `ambient_reality._scale_report` fără a slăbi pragurile `p95 <= 100 ms` / `>= 10 ev/s`, rezolvă `canvas.json` și `action_approvals.json` din `Orchestrator` prin `data_path(...)` sub `JARVIS_HOME` (eliminând partajarea `memory_logs/` relativ la CWD între workeri xdist sau instalări relocate) și izolează `JARVIS_HOME` / `JARVIS_KEY_DIR` per test în `test_reality_evidence.py` și `test_reality_harness.py`.

## F47 · upgrade acuratețe OCR Workspace: reparare SKU-uri confuzabile, celule multi-cuvânt/diacritice, separatori zecimali, subsol `Subtotal + TVA` și selecție `ro-RO` în WinRT
- item: 7
- stare: gata
- ramura: feat/f47-workspace-ocr-accuracy-upgrade
- cai: agents/core/workspace/extract.py, tests/test_workspace_windows_ocr_job.py, docs/FINISH_LINE_STATUS.md, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `python3 -m pytest tests/test_workspace_windows_ocr_job.py tests/test_workspace_ocr.py tests/test_workspace_documents_extract.py tests/test_workspace_extraction_process.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1527
- rollback: revert la #1527
- depinde: F46
- nota: extinde reconcilierea multi-scală din `agents/core/workspace/extract.py` fără a inventa text neimprimat: repară codurile SKU corupte prin caractere confuzabile OCR (`O`/`0`, `I`/`l`/`1`, `S`/`5`, `B`/`8`, `Z`/`2`, ex. `SKU-O1` / `5KU-02`) când ambele scale auxiliare coincid, recuperează celulele text multi-cuvânt (`Dosare plic`) și diacriticele românești pierdute (`Hartie A4` → `Hârtie A4`) pe consens dublu, repară separatorii zecimali inversați (`.` vs `,`) sau citiți ca `1`/`7` (`3100` → `3,00`) doar când aritmetica `cant * preț == valoare` îi demonstrează, confirmă totalul facturilor cu subsol `Subtotal + TVA/VAT == Total` nenul și prioritizează pachetul `ro-RO` înainte de `en-US` în motorul Windows WinRT OCR pentru `eng+ron`.

## F48 · legare `FileScope` pentru `nerva kanban boards default-workdir` (`show --json`), diagnostice `ocr` / `ai_graph` în `nerva doctor` și de-flake SSE stream timeout
- item: 8
- stare: gata
- ramura: feat/f48-kanban-cli-workdir-and-doctor-readiness
- cai: agents/core/kanban/upstream/compat.py, agents/core/kanban/cli.py, agents/core/kanban/cli_parser.py, agents/core/kanban/cli_upstream/boards.py, scripts/doctor.py, docs/TROUBLESHOOTING.md, tests/test_pending_input_web.py, tests/test_f48_kanban_cli_workdir_and_doctor.py, docs/finish/QUEUE.md, docs/ai_graph.json, project-status.json
- dovada: `python3 -m pytest tests/test_f48_kanban_cli_workdir_and_doctor.py tests/test_hermes_kanban_cli.py tests/test_cli_shell_completion.py tests/test_doctor.py tests/test_troubleshooting_docs.py tests/test_pending_input_web.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1528
- rollback: revert la #1528
- depinde: F47
- nota: leagă `nerva kanban boards create --default-workdir` și `boards set-default-workdir <slug> [path]` prin `FileScope` (`resolve_board_workdir`, acceptând exclusiv directoare existente și absolute în rădăcinile permise și reparând golirea `default_workdir` când `path` este omis, în timp ce `boards rm --delete` rămâne nelegat), adaugă `--json` și afișarea `default_workdir` / `project_id` în `boards show`; extinde `scripts/doctor.py` și `docs/TROUBLESHOOTING.md` cu verificările consultative `ocr` (`tesseract` + `pdftoppm` pe POSIX / WinRT PowerShell pe Windows) și `ai_graph` (`verify_fast`) care nu blochează niciodată codul de ieșire `0`; mărește timeout-ul implicit al helperului SSE `event()` din `tests/test_pending_input_web.py` de la `2s` la `10s` pentru a elimina `TimeoutError`-urile tranzitorii la inițializarea `checkpoints.db` sub `pytest-xdist`.

## F49 · paritate TSX `k.ui.*` pe 5 limbi în Kanban HUD, formule `ROUND`/multi-arg + Mermaid `&`/`BT`/`RL` + Calculator `S-004` în Visual Workshop și design-system + i18n EN/RO în `WorkshopPublications`
- item: 9
- stare: gata
- ramura: feat/f49-kanban-tsx-i18n-workshop-formulas-and-publications
- cai: frontend/src/panels/kanban/i18n.ts, frontend/src/panels/kanban/KanbanView.tsx, frontend/src/panels/kanban/board-switcher.tsx, frontend/src/panels/kanban/board.tsx, frontend/src/panels/kanban/drawer.tsx, frontend/src/kanban-drawer.test.tsx, frontend/src/test/f45-kanban-locale-and-a11y.test.tsx, frontend/src/workshop-studio/worksheet.ts, frontend/src/workshop-studio/SvgDiagramRenderer.tsx, frontend/src/workshop-studio/OfficeFileEditor.tsx, frontend/src/workshop-studio/WorkshopCalculator.tsx, frontend/src/workspace/i18n/messages/common.ts, frontend/src/workspace/shell/Sidebar.tsx, frontend/src/workspace/pages/WorkshopPublications.tsx, frontend/src/test/f49-kanban-workshop-and-publications.test.tsx, agents/web/v2/, agents/web/workspace/, docs/SPARKS.md, mobile/PARITY.md, docs/FINISH_LINE_STATUS.md, docs/WORKSHOP_ROADMAP.md, docs/design/HUD_V2_REMAINING.md, docs/handoff/antigravity-2026-11-14/CONTINUATION_LEDGER.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `python3 -m pytest tests/test_hud_v2_parity.py tests/test_web_asset_manifest_integrity.py tests/test_doc_reference_integrity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1529
- rollback: revert la #1529
- depinde: F48
- nota: conectează `useKanban()` (`k.ui.*`, `119` chei cu paritate pe `en`, `ro`, `ja`, `zh`, `zh-hant` și identitate caracter-cu-caracter pentru `en`) în toate componentele TSX Kanban (`KanbanView`, `board-switcher`, `board`, `drawer`); extinde `worksheet.ts` cu `ROUND(expr[, digits])` și argumente multiple separate prin virgulă pentru `SUM`, `AVERAGE`, `MIN`, `MAX`, `COUNT`, `COUNTA`; extinde `SvgDiagramRenderer.tsx` cu muchii multi-nod `&` (`A & B --> C`), ordonare inversată a rangurilor pentru `BT`/`RL` și directiva `direction`, plus ancorarea săgeților pe latura orientată spre țintă; localizează în română mesajele de refuz/validare/stocare din `OfficeFileEditor.tsx`; livrează `S-004` în `WorkshopCalculator.tsx` (buton `Reset values` / `Restabilește valorile` și copiere în clipboard per rezultat); aduce `WorkshopPublicationsPage` pe shell-ul Workspace (`PageHeader`, `Notice`, `LoadingBlock`, `EmptyState`, `Card`, `Button`), adaugă ruta în `Sidebar.tsx` și cheile EN/RO `workshopPublications.*` în `common.ts`, și recompilează bundle-urile `agents/web/v2/` și `agents/web/workspace/`.

## F50 · de-flake `test (windows-latest)` pe `main`: plafonare IEEE-754 1-ULP pe deadline-uri (`OllamaBackend`, `file_search`), aliniere la microsecunde în `MemoryProposalStore.session_clean` și ferestre de sincronizare NTFS/xdist
- item: 9
- stare: gata
- ramura: fix/f50-windows-ci-deadline-and-clock-deflakes
- cai: agents/core/llm/request_context.py, agents/core/agent.py, agents/core/llm/base.py, agents/core/file_tools.py, agents/core/learning/memory_proposals.py, tests/test_f50_windows_ci_deflakes.py, tests/test_file_mutation_receipts.py, tests/test_h487_owner_once_outcomes.py, tests/test_os_incremental_vault.py, tests/test_h310_web_parity.py, tests/test_workspace_windows_ocr_job.py, tests/test_workspace_sqlite_cancellation.py, docs/FINISH_LINE_STATUS.md, docs/WORKSHOP_ROADMAP.md, docs/handoff/antigravity-2026-11-14/CONTINUATION_LEDGER.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `python3 -m pytest tests/test_f50_windows_ci_deflakes.py tests/test_ollama_no_think.py tests/test_file_search.py tests/test_h443_review_loop.py tests/test_file_mutation_receipts.py tests/test_h487_owner_once_outcomes.py tests/test_os_incremental_vault.py tests/test_h310_web_parity.py tests/test_workspace_windows_ocr_job.py tests/test_workspace_sqlite_cancellation.py tests/test_doc_reference_integrity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- dovada-ci: `test (ubuntu-latest)`, `hud-v2-build`, `in-sync` și `SAST (bandit — blocking gate)` pe PR #1530
- rollback: revert la #1530
- depinde: F49
- nota: elimină cele 9 cauze de instabilitate observate pe `test (windows-latest)` și sub `pytest-xdist` pe `main`: plafonează `remaining` la `wall_seconds` în `OllamaBackend._primary_wait` și la `MAX_SEARCH_SECONDS` în `file_tools._py_regex_scan` (eliminând depășirea IEEE-754 de 1 ULP `450.00000000000045 > 450` și `10.000000000000057 > 10.0` la traversarea granițelor de exponent `2**12` / `2**9` pe `QueryPerformanceCounter`); aliniază ceasul implicit al `MemoryProposalStore` la `datetime.now(UTC).timestamp()` și compară direct obiecte `datetime` UTC în `session_clean` (eliminând rata de eșec de `12.9%` din `math.floor(admitted * 1_000_000) / 1_000_000` pe același tick Windows); decuplează timeout-ul global al procesului (`5.0s`) de `OCR_PAGE_TIMEOUT_SECONDS` (`0.05s`) în `test_workspace_windows_ocr_job.py`, măsoară latența `/heartbeat` după finalizarea hash-ului de parolă în `test_workspace_sqlite_cancellation.py`, mărește ferestrele de barieră/livrare SQLite NTFS în `test_file_mutation_receipts.py` (`2s -> 10s`), `test_h487_owner_once_outcomes.py` (`20ms -> 250ms`), `test_os_incremental_vault.py` (minimul din până la 3 citiri calde `< 200 ms`) și `test_h310_web_parity.py` (margine de `520 ms` pentru 2 valuri PDF sub bugetul strict sub 3 valuri).

## F51 · planul master și coada de paritate comparativă (ChatGPT, Claude, Antigravity, OpenCode, Hermes v0.23.6) salvate pe GitHub
- item: decizie:2026-12-07
- stare: gata
- ramura: docs/f51-comparative-parity-plan
- cai: docs/plans/2026-12-07-comparative-parity-unfreeze-plan.md, docs/finish/QUEUE.md, docs/WORKSHOP_ROADMAP.md, docs/handoff/antigravity-2026-11-14/CONTINUATION_LEDGER.md
- dovada: `python3 -m pytest tests/test_finish_script.py tests/test_doc_reference_integrity.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- rollback: revert la PR-ul F51
- depinde: F50
- nota: persistă pe GitHub decizia ownerului din `2026-12-07` și specificațiile tehnice complete + protocolul de continuare multi-sesiune/multi-agent pentru cele 7 pachete comparative rămase (`F52`–`F58`: `B01`, `HX-13`, `D01`, `C05`, `E04`, `A04`, `HX-18`/`HX-22`), păstrând neschimbate toate limitele dure din `AGENTS.md`.

## F52 · retenție locală durabilă a atașamentelor imagine din Chat peste repornirea hub-ului + ștergere explicită și integrare cu `retention.py` / `data_purge.py` (`B01`)
- item: decizie:2026-12-07
- stare: gata
- ramura: feat/f52-durable-chat-image-retention
- cai: agents/core/llm/vision_history.py, agents/core/memory/conversation.py, agents/core/routers/composer_vision.py, agents/core/retention.py, agents/core/data_purge.py, frontend/src/composer-images.tsx, frontend/src/api/schema.gen.ts, frontend/src/test/composer-selected-ollama.test.tsx, frontend/src/test/f52-composer-images-retention.test.tsx, agents/web/v2/, agents/web/workspace/, tests/_snapshots/openapi_surface.json, tests/_snapshots/route_auth.json, tests/_snapshots/route_surface.json, tests/test_f52_durable_composer_vision.py, docs/test-manual/14-api-surface-sweep.md, docs/design/HUD_V2_REMAINING.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP.md, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `python3 -m pytest tests/test_composer_vision.py tests/test_f52_durable_composer_vision.py tests/test_h277_active_image_history.py tests/test_h277_active_image_followup.py tests/test_h277_selected_ollama.py tests/test_route_parity_guard.py tests/test_openapi_parity_guard.py tests/test_hud_v2_parity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- rollback: revert la PR-ul F52
- depinde: F51
- nota: închide diferența comparativă `B01` (`WP-18` screenshot follow-up față de OpenCode/OpenClaw/ChatGPT/Claude): persistă local sub `data_root()/composer_vision` (`0o700` director / `0o600` fișiere atomice, verificare SHA-256 la rehidratare, plafon `64 MiB` / `32` mânere / TTL `7` zile) atașamentele imagine revizuite ale conversației peste repornirea hub-ului și `resume_session`, fără a scrie niciodată octeți de imagine în snapshot-urile de conversație și rotind instanța la `clear`/rewind/istoric extern; integrează curățarea expirărilor în `retention.run_retention` și ștergerea completă în `data_purge.purge_data`; adaugă rutele owner-only `DELETE /api/vlm/composer/active-images/{handle}` și `DELETE /api/vlm/composer/active-images` conectate EN/RO în `ComposerImages` (`Saved locally` / `Salvat local`, `Delete` / `Șterge` și `Clear saved images` / `Șterge imaginile salvate`).

## F53 · cutie de rezultate necitite în panoul HUD `Jobs` și continuare directă în Chat pentru rulările programate de tip `agent` (`HX-13`)
- item: decizie:2026-12-07
- stare: gata
- ramura: feat/f53-jobs-unread-inbox-and-continue
- cai: agents/core/autonomy/jobs_outputs.py, agents/core/autonomy/jobs.py, agents/core/routers/jobs.py, frontend/src/panels/jobs.tsx, frontend/src/api/schema.gen.ts, frontend/src/test/f53-jobs-inbox.test.tsx, agents/web/v2/, agents/web/workspace/, tests/_snapshots/openapi_surface.json, tests/_snapshots/route_auth.json, tests/_snapshots/route_surface.json, tests/test_f53_jobs_inbox_continue.py, docs/test-manual/14-api-surface-sweep.md, docs/design/HUD_V2_REMAINING.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP.md, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `python3 -m pytest tests/test_f53_jobs_inbox_continue.py tests/test_h453_complete_job_output.py tests/test_h454_job_context.py tests/test_route_parity_guard.py tests/test_openapi_parity_guard.py tests/test_hud_v2_parity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- rollback: revert la PR-ul F53
- depinde: F52
- nota: închide diferența comparativă `HX-13` (Hermes `v0.23.6` / ChatGPT Tasks): extinde `JobOutputs` cu tabela mărginită `job_run_inbox` (`read_at`, `continued_session_id`, clasificare `agent`/`script`/`reminder`), expune `unread_inbox_count` pe `GET /api/jobs` și rutele admin `GET /api/jobs/inbox`, `POST /api/jobs/inbox/{run_id}/read` și `POST /api/jobs/inbox/{run_id}/continue` (care inițializează sau reutilizează idempotent pe doi clienți o conversație privată cu citarea rulării pentru joburile `agent`, refuză determinist cu `409` joburile `script`/non-agent și lasă neschimbate joburile aflate în pauză), plus regiune accesibilă EN/RO în `JobsPanel` cu navigare în `/v2/cockpit`.

## F54 · planuri de execuție multi-pas editabile înainte de rulare în taskurile din Visual Workshop (`D01`)
- item: decizie:2026-12-07
- stare: gata
- ramura: feat/f54-workshop-editable-task-plans
- cai: agents/core/routers/workshop_tasks.py, frontend/src/workshop-studio/WorkshopBoardTasks.tsx, frontend/src/workshop-studio/WorkshopBoardTasks.css, frontend/src/workshop-studio/api.ts, frontend/src/workshop-studio/strings.ts, frontend/src/api/schema.gen.ts, frontend/src/test/f54-workshop-editable-plans.test.tsx, agents/web/v2/, agents/web/workspace/, tests/_snapshots/openapi_surface.json, tests/_snapshots/route_auth.json, tests/_snapshots/route_surface.json, tests/test_hud_v2_parity.py, tests/test_f54_workshop_editable_plans.py, docs/test-manual/14-api-surface-sweep.md, docs/design/HUD_V2_REMAINING.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP.md, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `python3 -m pytest tests/test_workshop_tasks.py tests/test_f54_workshop_editable_plans.py tests/test_route_parity_guard.py tests/test_openapi_parity_guard.py tests/test_hud_v2_parity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- rollback: revert la PR-ul F54
- depinde: F53
- nota: închide diferența comparativă `D01` (Google Antigravity / Claude Cowork / OpenCode Plan Mode): extinde `POST /api/workshop/boards/{board_id}/tasks` cu `mode: "immediate" | "plan_first"` (implicit `"immediate"`), descompunere deterministă locală în pași editabili persistați în `board_task_results.plan_state` peste repornirea hub-ului (`status: "awaiting_plan_approval"`), `PUT /api/workshop/boards/{board_id}/tasks/{task_id}/plan` cu CAS pe `expected_revision` (`409` la conflict, `400` fără pași activi) și `POST /api/workshop/boards/{board_id}/tasks/{task_id}/execute` care blochează revizia aprobată, transmite ordinea, excluderile și notele de ghidare în promptul mărginit și păstrează poarta `WP-10` de aprobare pe card, plus editor interactiv EN/RO în `WorkshopBoardTasks`.

## F55 · diagrame SVG locale extinse (`sequenceDiagram`, `stateDiagram`, `erDiagram`, `mindmap`) și click pe nod „Ask in Chat” cu citări `SourceRange` în Visual Workshop (`C05`)
- item: decizie:2026-12-07
- stare: gata
- ramura: feat/f55-workshop-diagrams-and-node-chat
- cai: agents/core/routers/workshop_studio.py, agents/core/workshop_studio.py, frontend/src/workshop-studio/SvgDiagramRenderer.tsx, frontend/src/pages/WorkshopPage.tsx, frontend/src/pages/WorkshopPage.css, frontend/src/workshop-studio/strings.ts, frontend/src/workshop-card-ref.ts, frontend/src/composer-workshop-card.tsx, frontend/src/test/f55-diagrams-and-node-chat.test.tsx, agents/web/v2/, agents/web/workspace/, tests/test_f55_workshop_diagram_families.py, docs/design/HUD_V2_REMAINING.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP.md, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `npm --prefix frontend run typecheck`
- dovada: `python3 -m pytest tests/test_f55_workshop_diagram_families.py tests/test_workshop_studio.py tests/test_hud_v2_parity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- rollback: revert la PR-ul F55
- depinde: F54
- nota: închide diferența comparativă `C05` (Claude Artifacts / Gemini Notebook Mind Maps / Miro Flows): extinde `SvgDiagramRenderer.tsx` (și validarea din `workshop_studio.py`) cu randare SVG locală deterministă fără dependențe externe și fără riscuri XSS pentru `sequenceDiagram`, `stateDiagram`/`stateDiagram-v2`, `erDiagram` și `mindmap`, cu selecție accesibilă din tastatură (`Enter` / `Space`) pe fiecare nod/participant/entitate/temă, plus bară inspectoare EN/RO în `WorkshopPage.tsx` care extrage citările `SourceRange` asociate și trimite nodul + pasajele sursă direct în Chat (`Ask in Chat` / `Întreabă în Chat`).

## F56 · vizualizator local Git Diff, comentarii inline pe fișier/linie și pregătire guvernată de ciornă PR prin `WriteBack` (`E04`)
- item: decizie:2026-12-07
- stare: gata
- ramura: feat/f56-local-git-diff-code-review
- cai: agents/core/routers/code_review.py, agents/core/writeback_connectors.py, agents/web.py, frontend/src/panels/code-review.tsx, frontend/src/console-routes.ts, frontend/src/gap.tsx, frontend/src/nav/areas.ts, frontend/src/nav/areas.test.ts, frontend/src/api/schema.gen.ts, frontend/src/test/f56-code-review-panel.test.tsx, desktop/src-tauri/hud-routes.json, agents/web/v2/, agents/web/workspace/, tests/_snapshots/openapi_surface.json, tests/_snapshots/route_auth.json, tests/_snapshots/route_surface.json, tests/test_hud_v2_parity.py, tests/test_f56_code_review_router.py, docs/test-manual/14-api-surface-sweep.md, docs/design/HUD_V2_REMAINING.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP.md, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `python3 -m pytest tests/test_f56_code_review_router.py tests/test_writeback_connectors.py tests/test_live_rails_flags.py tests/test_route_parity_guard.py tests/test_openapi_parity_guard.py tests/test_hud_v2_parity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- rollback: revert la PR-ul F56
- depinde: F55
- nota: închide diferența comparativă `E04` (Google Antigravity / OpenCode / Cursor Local Diff & Review): adaugă routerul `admin_guard` `agents/core/routers/code_review.py` izolat prin `FileScope` și `worktrees.require_plain` / `worktrees.run_git` (`--no-color`, `--no-ext-diff`, `--no-textconv`, refuz pe referințe cu `-` la început), sesiuni locale durabile de code review (`0o700`/`0o600` sub `data_path("code_review")`) cu comentarii inline `(file_path, side, line_number, severity, resolved)`, compilare Markdown de ciornă PR și predare guvernată `ask`-tier prin `writeback_connectors` (`github_pr.create_draft_pr`, `draft=True`), plus panoul EN/RO `CodeReviewPanel` (`/v2/console/code-review` sub `Build`).

## F57 · constructor Deep Research multi-pas cu verificare deterministă a citatelor și export direct în card Visual Workshop cu `SourceRange` (`A04`)
- item: decizie:2026-12-07
- stare: gata
- ramura: feat/f57-quote-verified-deep-research
- cai: agents/core/acquisition/research.py, agents/core/routers/research_reports.py, agents/web.py, frontend/src/workshop-studio/WorkshopDeepResearch.tsx, frontend/src/workshop-studio/api.ts, frontend/src/workshop-studio/strings.ts, frontend/src/pages/WorkshopPage.tsx, frontend/src/api/schema.gen.ts, frontend/src/test/f57-deep-research-workshop.test.tsx, agents/web/v2/, agents/web/workspace/, tests/_snapshots/openapi_surface.json, tests/_snapshots/route_auth.json, tests/_snapshots/route_surface.json, tests/test_hud_v2_parity.py, tests/test_f57_deep_research_reports.py, docs/test-manual/14-api-surface-sweep.md, docs/design/HUD_V2_REMAINING.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP.md, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `python3 -m pytest tests/test_f57_deep_research_reports.py tests/test_h32_governed_research.py tests/test_route_parity_guard.py tests/test_openapi_parity_guard.py tests/test_hud_v2_parity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- rollback: revert la PR-ul F57
- depinde: F56
- nota: închide diferența comparativă `A04` (ChatGPT Deep Research / Claude Research / Hermes `grounded-citations`): adaugă `QuoteGroundingVerifier`, `DeepResearchReportStore` (`0o700`/`0o600` sub `data_path("research_reports")`) și `DeepResearchBuilder` în `agents/core/acquisition/research.py` (descompunere deterministă în sub-întrebări mărginite `1..5`, verificare pe fiecare citat ca `exact_match` / `normalized_match` / `unverified_quote` cu offset-uri de caractere și linii 1-indexate, `live_network_llm_calls = 0`), routerul `agents/core/routers/research_reports.py` (`POST/GET /api/research/reports`, `GET /api/research/reports/{report_id}`, `POST .../to-workshop` care creează card Workshop cu citări `SourceRange` în `source_receipt`), plus lansatorul EN/RO `WorkshopDeepResearch` în `WorkshopPage.tsx`.

## F58 · leasing vizibil de preluare umană a browserului (`Take over` / `Hand back`) și completare oarbă de credențiale din seif legată la origine HTTPS (`HX-18`, `HX-22`)
- item: decizie:2026-12-07
- stare: gata
- ramura: feat/f58-browser-takeover-and-blind-vault
- cai: agents/core/browser_broker.py, agents/core/routers/browser_broker.py, frontend/src/panels/browser-broker.tsx, frontend/src/api/schema.gen.ts, frontend/src/test/f58-browser-broker-takeover.test.tsx, agents/web/v2/, agents/web/workspace/, tests/_snapshots/openapi_surface.json, tests/_snapshots/route_auth.json, tests/_snapshots/route_surface.json, tests/test_f58_browser_takeover_and_blind_vault.py, docs/test-manual/14-api-surface-sweep.md, docs/design/HUD_V2_REMAINING.md, docs/WORKSHOP_ROADMAP.md, docs/handoff/antigravity-2026-11-14/CONTINUATION_LEDGER.md, mobile/PARITY.md, docs/finish/QUEUE.md, docs/ai_graph.json, docs/AI_MAP.md, docs/AI_MAP_CLOUD.md, project-status.json, README.md, GO_LIVE_PLAN.md, NERVA.md, STATUS.md
- dovada: `python3 -m pytest tests/test_h086_browser_broker.py tests/test_f58_browser_takeover_and_blind_vault.py tests/test_route_parity_guard.py tests/test_openapi_parity_guard.py tests/test_hud_v2_parity.py tests/test_finish_script.py -q -p no:cacheprovider`
- dovada: `python3 scripts/ai_graph.py verify-fast --strict`
- dovada: `python3 scripts/status_sync.py --check --reuse-test-counts`
- rollback: revert la PR-ul F58
- depinde: F57
- nota: închide diferențele comparative `HX-18`, `HX-22` și `E03` (Hermes `v0.23.6` / Google Antigravity): extinde `BrowserControlBroker` și `routers/browser_broker.py` cu leasing vizibil de preluare umană (`POST /api/browser/broker/sessions/{session_id}/takeover` care blochează pașii agenților cu `409 human_takeover_active` și `POST .../handback` cu notă operator), plus completare oarbă de credențiale din `SecretStore`/`SecretBroker` (`POST .../vault-fill`) validată strict pe origine HTTPS exactă (`scheme == "https"`, `host`, `port`, guard SSRF, zero octeți secreți în răspunsuri, jurnale, transcripturi sau excepții) și interfață EN/RO în `BrowserBrokerPanel`.


## Verificat și lăsat în afara cozii

- `agents/core/routers/webhooks.py` și `frontend/src/panels/webhooks.tsx` sunt declanșatoarele
  de intrare (H10.8, H153, H200): un sistem extern apelează `POST /api/webhooks/{id}` și pornește
  un agent. Nu sunt „canalele webhook” de mesagerie aprobate pentru eliminare la 2026-11-25.
- `frontend/src/workspace/pages/admin/EmailSection.tsx` este configurarea SMTP a Nerva Workspace
  (invitații, livrarea rapoartelor, emailuri aprobate). Nu este canalul de mesagerie „email”.
- Ambele rămân până la un „da” separat al ownerului, cu lista de comutatoare, rute, panouri și teste.
