# Prompt destination attribution (H381)

For the eight local text tasks, **Network Monitor** also shows the task ID
beside the requested destination. The ledger accepts only known task names.
This adds a category of activity to local history, including after a restart.
Earlier records and calls outside a task scope have no task label. The field
contains no model ID, profile name or prompt. A recorded attempt can precede
an HTTP failure. It does not confirm that a response arrived.

The [two-role test](../tests/test_auxiliary_route_evidence.py) sends synthetic
title and review prompts to loopback test servers that speak the LM Studio and
Ollama protocols. For Ollama it also checks the local selector and the context
limit associated with that selector. Both trials check the
two model IDs at the receiver and the task and port on each attempt, including
a review that returns HTTP 503. See [Model Setup](DAILY_USE_P0.md#choose-the-local-model-for-a-side-task).

HTTP model requests record a `llm:<backend>` event at the request hook or admitted
transport entry. The recent event contains the observed hostname, effective network
port, method, local flag, admission result, and whether it is live, restored, or
unsaved. The port is an integer
from 1 through 65535. Older rows and sources without a port have `null`. Host-only
aggregates retain their existing meaning. The ledger contains no prompt, URL path,
query, headers, or credentials.

Plugin-mediated HTTP sends use the same event shape. Their recorder receives the
logical request URL solely to extract the port, including the default for HTTP and
HTTPS. A malformed port leaves a host-only blocked row. The URL itself is discarded.

`tests/test_h381_prompt_attribution.py` sends a synthetic prompt to an actual loopback
HTTP responder through the LM Studio backend. It checks the bytes received by that
responder against the model ledger's host and port after persistence. It also checks
that a legacy ledger opens with an unknown port. This establishes physical attribution
for the tested HTTP path. A proxy may change the physical next hop. The event records
admission before transport and cannot establish successful delivery or which weights answered.

`tests/test_h381_every_wire_arrives_where_the_ledger_says.py` does the same for the cloud wires: Claude, Gemini,
OpenRouter, an OpenAI-compatible provider, DeepInfra, OpenAI Responses, xAI and an adopted provider (DeepSeek), each
for a plain answer, a stream and a tool turn. The hub's own HTTP client, certificate check and address checks run
unchanged. Outside the process the test answers name lookups and ends every connection at one TLS server, which tells
from the connection, not from a header, for which host the bytes were meant. The prompt arrives once, at the host and
port that the one row on disk names, and a redirect takes it nowhere else.

`tests/test_h381_no_bare_model_client.py` scans prompt-carrying Python modules for
client construction outside the ledgered entry point. Its dynamic-class probes cover
`type(client)(...)`, an alias of that class, `client.__class__(...)`, and `__mro__` /
`__bases__` reads. In the modules that carry prompts the rule does not depend on what the
object is: an object's class may be compared or named, and any other use of it has to be
listed with a reason, as has every store that puts another transport into a client. The scan
also checks a host attribute assigned after construction on a
known sender instance, including direct assignment, `setattr`, `vars`, and `__dict__`.
The Qdrant and Neo4j cases are pinned by regression tests. The scan is static, so
a class that arrives through a container or another module's function, code made from text,
and native extensions remain outside its proof.

The admin network calls API exposes each recent event's `port`. The desktop
Network Monitor shows the requested host and port for model events. Older
records retain their host alone. Restoring an older ledger at the same path
reruns the schema upgrade. Mobile stays unchanged. Concurrent requests to
the same endpoint still lack a per-turn correlation identifier.
