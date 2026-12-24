# Short browser check: how long it takes

Question for the owner: should the short check (`npm run e2e:smoke`) run on pull requests? Decision D1
([CI posture](../decisions/2026-09-02-cto-ci-posture-and-1.0-freeze.md)) allows about three more minutes
there. A pull request waits for the whole job, so the number to decide from is the whole job on GitHub,
with the package and browser installation, not the time of the tests.

**Status: the ten GitHub runs are not taken yet.** They need the branch on GitHub.

## On a developer machine

Ten runs one after another on 24 December 2026, four shared 2.1 GHz cores with a load of 8 to 14, packages
and browser already installed (Chromium headless shell, Playwright build 1243, not the 1255 that the package
asks for). All ten passed.

| | shortest | median | longest |
| --- | --- | --- | --- |
| The five tests | 19.1 s | 20.9 s | 23.7 s |
| The whole command, with the hub's start and stop | 28.8 s | 31.8 s | 37.7 s |

With the page's start script made unreachable, all five tests failed and the command took 120 s.

## On GitHub

Before the first test, the full HUD E2E job needed 48 s in run 51456999578 and 43 s in run 49020689101
(checkout, Python packages, `npm ci`, Chromium with its system packages; caches were warm). That and the table
above suggest a whole job of one and a half to two minutes. It is an estimate, not a measurement.

Start ten runs on a branch that has this workflow:

```bash
for i in $(seq 10); do gh workflow run e2e.yml --ref <branch> -f suite=smoke; done
```

When they have finished, print the seconds of the whole job and of the tests with the hub's start, one line per run:

```bash
gh run list -w e2e.yml -b <branch> -e workflow_dispatch -L 10 --json databaseId --jq '.[].databaseId' |
while read -r id; do
  gh run view "$id" --json jobs --jq '.jobs[] | select(.name == "e2e (smoke)")
    | [(.completedAt|fromdate) - (.startedAt|fromdate),
       (.steps[] | select(.name == "Short browser check") | (.completedAt|fromdate) - (.startedAt|fromdate))] | @tsv'
done
```

Each run's summary page shows the same two times and says whether the whole job is over three minutes.

| Run | Whole job | Tests, with the hub's start |
| --- | --- | --- |
| 1 to 10 | not taken yet | not taken yet |
