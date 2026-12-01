// Loads extension.js with the GNOME Shell modules replaced by inert stand-ins, so a syntax or
// top-level error fails here instead of in the running shell. Run: gjs -m tests/js/check_extension.js <stubbed copy>
const path = ARGV[0];
const module = await import(`file://${path}`);
if (typeof module.default !== 'function') throw new Error('extension.js has no default export class');
if (typeof module.loadChoices !== 'function') throw new Error('loadChoices missing');
print('ok');
