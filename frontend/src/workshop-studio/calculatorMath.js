// Shared by Workshop and its offline file. Keep this module independent of the app.
const numberPattern = /^-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;

function parsedNumber(value) {
  if (!numberPattern.test(value.trim())) return undefined;
  const parsed = Number(value);
  return Number.isFinite(parsed) && Math.abs(parsed) <= 1e9 ? parsed : undefined;
}

export function display(value, lang) {
  if (value === undefined) return '—';
  if (value === 0) return '0';
  if (Math.abs(value) < 1e-6 || Math.abs(value) >= 1e12) return value.toExponential(6);
  return new Intl.NumberFormat(lang === 'ro' ? 'ro-RO' : 'en-US', { maximumSignificantDigits: 10 }).format(value);
}

export function calculate(calculator, values, lang) {
  const calculated = Object.create(null);
  for (const field of calculator.fields) {
    const raw = values[field.id] ?? '';
    calculated[field.id] = parsedNumber(lang === 'ro' ? raw.replace(',', '.') : raw);
  }
  for (const result of calculator.results) {
    const nums = result.inputs.map((input) => calculated[input]);
    let value;
    if (nums.every((input) => input !== undefined)) {
      if (result.op === 'sum') value = nums.reduce((a, b) => a + b, 0);
      else if (result.op === 'subtract') value = nums[0] - nums[1];
      else if (result.op === 'multiply') value = nums.reduce((a, b) => a * b, 1);
      else if (nums[1] !== 0) value = nums[0] / nums[1];
    }
    calculated[result.id] = Number.isFinite(value) ? value : undefined;
  }
  return calculated;
}
