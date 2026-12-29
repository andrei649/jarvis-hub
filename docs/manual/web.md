---
summary: Give a question a web page to read, let the model search and read by itself, watch a page for changes, and name the websites that Nerva may not open.
pages: /v2/chat, /v2/console/integrations, /v2/jobs, /v2/console/settings, /v2/console/network-monitor
commands: nerva config set, nerva jobs create, nerva jobs list, nerva portal tools
settings: llm.tool_loop_enabled, llm.tool_loop_web_search_cap, security.website_blocklist
variables: NERVA_WEB_BACKEND, NERVA_WEB_PROVIDER_TIER, SEARXNG_URL, NERVA_TASK_MEDIATION, NERVA_ACTION_KERNEL
tests: tests/test_h412_page_refs.py, tests/test_web_tools.py, tests/test_h310_web_parity.py, tests/test_job_url_monitor.py, tests/test_h492_website_policy.py, tests/test_h492_entrypoints.py, tests/test_h607_web_source_comparison.py, tests/test_h517_third_party_backends.py, tests/test_h041_nous_portal_gateway.py
---
# The web

Nerva can search the web and read pages, so that an answer rests on what is written there today. You can also hand it one page yourself.

## What it does

- **Reads the page you name.** Put `@url:` and an address into a message. Nerva reads the page once and adds its text to that message only. Web pages, plain text and PDF work.
- **Searches and reads by itself**, when you switch on `llm.tool_loop_enabled`. The model looks for pages, opens up to five at once, and gets their text and addresses. As shipped, DuckDuckGo answers the search, without a key.
- **Uses the search service you choose**: your own SearXNG, or Tavily, Exa, Brave or Parallel with a key of yours. Exa, Brave and Parallel are asked only when you name them in `NERVA_WEB_BACKEND`. Your Nous Portal account can also search and read pages, after `nerva portal tools on web_search` or `web_extract`.
- **Uses a search program that somebody else wrote.** Give its address under **Connect → Integrations → Your own media backends**, then press **use for searches**. You read first what it will receive.
- **Watches a page or a feed**, with a switch and your yes for each look (see Limits). A job fetches an address on a schedule and asks the model only when something changed. For a feed, the model gets only the entries that are new.
- **Treats a page as something to read, never as an order.** After Nerva has read one, an action that the model proposes waits for your yes.
- **Knows how old a page is, when the page says so.** The model gets the date that a page, its server or the search service states, and when Nerva read it. Ask "how old is that page?". Without such a date it is told that none is known.
- **Leaves out the websites you refuse**, with all their subdomains, for search results, pages, redirects and the browser.

## Example

In a chat:

```
when does the boat leave? @url:https://example.com/timetable
```

The answer uses the timetable. If the page cannot be read, your message is still sent, and the model is told why, for example "the site answered 404".

To let the model search, and to keep one website out:

```bash
nerva config set llm.tool_loop_enabled true
nerva config set security.website_blocklist '{"enabled": true, "domains": ["example.net"], "shared_files": []}'
```

A running Nerva takes both over within 30 seconds. Now ask "Search the web for the opening hours of the city library, and give me the address of each page you used."

To look at a page every morning, put `NERVA_ACTION_KERNEL=1` and `NERVA_TASK_MEDIATION=enforce` in the file `.env`, restart Nerva, and then:

```bash
nerva jobs create --name "Timetable" --when "every day at 7" --action '{"type": "ask", "prompt": "Say in one sentence what changed."}' --options '{"monitor_url": "https://example.com/timetable"}'
```

At 7, a card asks whether Nerva may fetch the page. The first run remembers the page. A later run without a change ends with "Suppressed: no_change" and asks no model.

## Limits

- Pages are read without JavaScript and without your sign-ins. A page that needs either comes back empty or refused. The [browser](browser.md) is the way to such a page.
- Nerva opens no address on your own network, none that holds a key you saved, and none while the emergency stop is on. A PDF from the web may have up to 2 MB.
- There is no list of sources under an answer. The model has the addresses, so ask for them, and open them before you rely on a fact.
- For one answer the model sends its searches first, then reads pages that they found. After it has seen the results it does not search again, and it does not follow the links in a page. Send another message to go further.
- DuckDuckGo turns some automatic searches away. The model then gets an error or no results. For daily use, set up another service.
- Search words go to the search service, and the website sees a request from this computer. With `llm.tool_loop_enabled` off nothing is searched. With it on, a message that asks for a search ("Find the height of the Eiffel tower") sends that question at once, before the model answers, and a line beside the answer shows it.
- Each look at a watched page, and each redirect, waits for your yes, so it does not run unattended. The page may have up to 256 KB, and the job needs a model that is set up. The ready-made price watch asks the model to search instead, and needs `llm.tool_loop_enabled`.
- Nerva does not read the transcript of a YouTube video, and does not read posts on X. There is no connection for either.
- With an owner token set, `@url:` works in `nerva chat` with that token, and in a browser where you signed in as the owner. The pages at `localhost` do not send the token, so there it is refused. It never works from Telegram or in a job.
- The search services with a key were tested with stand-ins, not with real accounts. `python -m agents.core.web_benchmark --live` compares the ones you set up on the same public pages; it asks none of them until you add `--yes`.
- A page can state a wrong date, and DuckDuckGo gives none with its results.

## More

- [Search the web](../WEB_SEARCH.md): the services, their keys, what each refusal means
- [Your own media backends](../MEDIA_BACKENDS.md): what a search program has to answer
- [@file, @diff and @url](../SESSION_COMMANDS.md#file-diff-and-url--put-something-into-your-message)
- [Ready-made automations](../automation-blueprints.md#price-watch)
- [What leaves this computer](local-and-cloud.md)
