/* The players: a list that follows the live monitor, and their names, which LMS forgets minutes after one is switched off. */

const PLAYER_NAMES_KEY = 'hifi_dsp_player_names_v1';
let PLAYER_NAMES = {};
try { PLAYER_NAMES = JSON.parse(localStorage.getItem(PLAYER_NAMES_KEY)) || {}; } catch (_) {}

function rememberPlayerNames() {
  const named = (STATE.players || []).filter(pl => pl.playerid && pl.name && pl.name !== pl.playerid);
  const names = { ...PLAYER_NAMES, ...Object.fromEntries(named.map(pl => [pl.playerid.toLowerCase(), pl.name])) };
  if (JSON.stringify(names) === JSON.stringify(PLAYER_NAMES)) return;
  PLAYER_NAMES = names;
  try { localStorage.setItem(PLAYER_NAMES_KEY, JSON.stringify(names)); } catch (_) {}
}

function allKnownDevices() {
  const map = new Map(), caps = STATE?.player_caps || {};
  const add = (mac, name, ip, online = false, leader = '') => {
    const m = mac.trim().toLowerCase();
    if (m && !map.has(m)) map.set(m, { mac: m, name: name || PLAYER_NAMES[m] || m, ip, online, leader, maxRate: caps[m]?.max_rate || 0, channels: caps[m]?.channels || 2 });
  };
  // The port behind the address changes with every connection.
  for (const pl of (STATE?.players || [])) add(pl.playerid || '', pl.name, (pl.ip || '').replace(/:\d+$/, ''), !!pl.connected, pl.leader);
  for (const [mac, info] of Object.entries(caps)) add(mac, info.name, info.model || '', !!info.connected);
  const customDevs = STATE?.config?.custom_devices;
  if (Array.isArray(customDevs)) {
    for (const item of customDevs) if (item) add(String(item.mac || ''), String(item.name || ''), tr('Offline'));
  }
  for (const mac of Object.keys(STATE?.config?.device_bindings || {})) add(mac, '', tr('Bound'));
  return Array.from(map.values());
}

/* The name of the player whose preset and stream a synchronized one plays; the leader itself has none. */
function syncLeader(pl, players) {
  if (!pl.sync_master || pl.sync_master === pl.id) return '';
  return players.find(p => p.id === pl.sync_master)?.name || pl.sync_master;
}

const syncBadge = leader => (leader ? badge(tr('Synced · {leader}', { leader }), '', tr('Plays with the preset of {leader}', { leader })) : '');

/* Takes the players over from an answer of the live monitor. The settings, and with them all unsaved edits, are left alone. */
function followPlayers({ players = [], player_caps, partial }) {
  if (!STATE?.config || (partial && !players.length)) return; // LMS did not answer
  const before = JSON.stringify(allKnownDevices());
  STATE.players = players.map(pl => ({ playerid: pl.id, name: pl.name, ip: pl.ip, connected: pl.connected, leader: syncLeader(pl, players) }));
  STATE.player_caps = player_caps || {};
  rememberPlayerNames();
  if (JSON.stringify(allKnownDevices()) === before) return;
  renderPresetEditor();
  renderDevicesTab();
}
