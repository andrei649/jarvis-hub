/* What an OpenRouter image request may do with the providers behind OpenRouter: the `provider`
   object of its approval card (agents/core/llm/provider_routing.py build_provider_block), in words.
   The approval is bound to it, so a name or a value this file does not know is shown as it stands. */
const names = (value: unknown): string => (Array.isArray(value) ? value.map(String).join(', ') : JSON.stringify(value));

const SAY: Record<string, (value: unknown) => string> = {
  only: (value) => `only ${names(value)}`,
  ignore: (value) => `never ${names(value)}`,
  order: (value) => `first ${names(value)}`,
  sort: (value) => `ranked by ${String(value)}`,
  require_parameters: (value) => (value === true ? 'only providers that apply every setting of the request' : `require_parameters: ${JSON.stringify(value)}`),
  data_collection: (value) => (value === 'deny' ? 'never a provider that stores or trains on prompts'
    : value === 'allow' ? 'also providers that store or train on prompts' : `data_collection: ${JSON.stringify(value)}`),
};

export function providerLimits(routing: unknown): string {
  if (!routing || typeof routing !== 'object' || Array.isArray(routing)) return 'unavailable';
  const said = Object.entries(routing).map(([name, value]) => (Object.keys(SAY).includes(name) ? SAY[name](value) : `${name}: ${JSON.stringify(value)}`));
  return said.length ? said.join(' · ') : 'none';
}
