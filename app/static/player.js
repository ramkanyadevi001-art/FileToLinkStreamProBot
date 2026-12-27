'use strict';
(() => {
const $ = (id) => document.getElementById(id);
const file = JSON.parse($('file-data').textContent);
const newId = () => Math.random().toString(36).slice(2, 12);
const streamId = newId();           // tags this tab's requests so their speed can be read back
const code = encodeURIComponent(file.code);

// ── Download, copy link, speed: work with or without a player ────────────────
let downloadId = null;
let downloadActive = false;
let downloadClickedAt = 0;

const formatEta = (s) => s === null ? '--' : (s >= 60 ? Math.floor(s / 60) + 'm ' : '') + (s % 60) + 's';

document.querySelectorAll('[data-download]').forEach((link) => link.addEventListener('click', (event) => {
    // One download at a time from this page: a double tap must not start two
    if (downloadActive || Date.now() - downloadClickedAt < 3000) {
        event.preventDefault();
        $('download-status').textContent = 'This download is already running. Check your browser downloads.';
        return;
    }
    downloadClickedAt = Date.now();
    downloadId = newId();
    link.href = '/dl/' + code + '?tid=' + downloadId;
    $('download-progress').hidden = false;
    $('download-status').textContent = 'Starting...';
}));

async function readProgress(tid) {
    const response = await fetch('/api/progress/' + code + '?tid=' + tid);
    return response.ok ? response.json() : { found: false };
}

async function pollProgress() {
    try {
        if (!document.hidden) {
            const download = downloadId ? await readProgress(downloadId) : { found: false };
            if (download.found) {
                downloadActive = download.active;
                $('download-bar').style.width = download.percent + '%';
                $('download-status').textContent = download.active
                    ? download.percent + '% · ' + download.speed_mbps + ' MB/s · ETA ' + formatEta(download.eta_seconds)
                    : (download.percent >= 100 ? 'Sent in full' : 'Stopped at ' + download.percent + '%. Resume it from your browser downloads.');
            }
            const current = download.found && download.active ? download : await readProgress(streamId);
            $('fact-speed').textContent = current.found && current.active ? current.speed_mbps + ' MB/s' : '--';
        }
    } catch (error) {
        console.debug('Progress unavailable', error);
    }
    setTimeout(pollProgress, 1000);
}
pollProgress();

$('copy').addEventListener('click', async () => {
    const url = location.href.split('#')[0];
    try {
        await navigator.clipboard.writeText(url);
    } catch {
        // Plain-HTTP pages and some in-app browsers have no clipboard API
        const box = document.createElement('textarea');
        box.value = url;
        document.body.appendChild(box);
        box.select();
        const copied = document.execCommand('copy');
        box.remove();
        if (!copied) return prompt('Copy this link', url);
    }
    $('copy').textContent = 'Copied';
    setTimeout(() => { $('copy').textContent = 'Copy link'; }, 2000);
});

const player = $('player');
if (!player) return;

// ── Player ───────────────────────────────────────────────────────────────────
const video = $('video');
const seekBar = $('seek');
const directUrl = '/stream/' + code + '?tid=' + streamId;
const positionKey = 'pos:' + file.code;
const BROWSER_AUDIO = ['aac', 'mp3', 'opus', 'vorbis', 'flac'];

let tracks = null;
// Remux mode: FFmpeg serves one audio track as a stream that starts at `offset`
let remuxAudio = null;
let offset = 0;
let pendingSeek = null;       // position to apply once metadata is loaded
let retries = 0;
let scrubbing = false;
let idleTimer = null;
let lastSaved = 0;

const store = {
    get(key) { try { return localStorage.getItem(key); } catch { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch { /* private mode */ } },
    remove(key) { try { localStorage.removeItem(key); } catch { /* private mode */ } },
};

function formatTime(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return '--:--';
    const s = Math.floor(seconds), h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
    const pad = (n) => String(n).padStart(2, '0');
    return (h ? h + ':' + pad(m) : m) + ':' + pad(s % 60);
}

const duration = () => remuxAudio !== null || !Number.isFinite(video.duration)
    ? (tracks && tracks.duration) || NaN
    : video.duration;
const position = () => pendingSeek !== null ? pendingSeek : offset + video.currentTime;
const clamp = (value, low, high) => Math.min(Math.max(value, low), high);

function load(url, at, play) {
    pendingSeek = at > 0 ? at : null;
    player.classList.add('loading');
    player.classList.remove('failed');
    $('message').hidden = true;
    $('spinner-text').textContent = 'Loading';
    const rate = Number($('speed').value);
    video.src = url;
    video.loop = $('loop').checked && remuxAudio === null;
    video.load();
    video.playbackRate = video.defaultPlaybackRate = rate;
    if (play) video.play().catch(() => {});
}

function loadRemux(at, play) {
    offset = at;
    load('/remux/' + code + '?audio=' + remuxAudio + '&start=' + at.toFixed(2), 0, play);
    refreshCues();
}

function seekTo(target) {
    const total = duration();
    if (!Number.isFinite(total)) return;
    target = clamp(target, 0, total);
    if (remuxAudio !== null) {
        const local = target - offset;
        const ranges = video.seekable;
        const buffered = video.buffered;
        for (let i = 0; i < buffered.length; i++) {
            if (local >= buffered.start(i) && local <= buffered.end(i) && ranges.length) {
                video.currentTime = local;
                return;
            }
        }
        loadRemux(Math.min(target, Math.max(total - 1, 0)), !video.paused);
    } else if (video.readyState === 0) {
        pendingSeek = target;
    } else {
        video.currentTime = target;
    }
    updateTime(target);
}

let showRemaining = store.get('remaining') === '1';
function showTime(at, total) {
    const remaining = showRemaining && Number.isFinite(total);
    $('time').classList.toggle('remaining', remaining);
    $('time-now').textContent = remaining ? '-' + formatTime(Math.max(total - at, 0)) : formatTime(at);
}

function updateTime(at = position()) {
    const total = duration();
    showTime(at, total);
    $('time-total').textContent = formatTime(total);
    if (Number.isFinite(total)) $('fact-duration').textContent = formatTime(total);
    if (!scrubbing) seekBar.value = Number.isFinite(total) && total ? Math.round(at / total * 1000) : 0;
    seekBar.style.setProperty('--played', seekBar.value / 10 + '%');
    let end = 0;
    for (let i = 0; i < video.buffered.length; i++) {
        if (video.buffered.start(i) <= video.currentTime + 1) end = Math.max(end, video.buffered.end(i));
    }
    seekBar.style.setProperty('--buffered', Number.isFinite(total) ? clamp((offset + end) / total * 100, 0, 100) + '%' : '0%');
    seekBar.setAttribute('aria-valuetext', formatTime(at) + ' of ' + formatTime(total));
}

function savePosition() {
    const total = duration(), at = position();
    if (!Number.isFinite(total) || video.readyState === 0) return;
    if (at > total - 15) store.remove(positionKey);
    else if (at > 5) store.set(positionKey, at.toFixed(1));
}

let toastTimer = null;
function toast(text, action, run) {
    $('toast-text').textContent = text;
    const button = $('toast-action');
    button.hidden = !action;
    button.textContent = action || '';
    button.onclick = () => { $('toast').hidden = true; run && run(); };
    $('toast').hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $('toast').hidden = true; }, 7000);
}

function fail(text, action, run) {
    player.classList.add('failed');
    player.classList.remove('loading', 'buffering', 'idle');
    $('message-text').textContent = text;
    const button = $('message-action');
    button.hidden = !action;
    button.textContent = action || '';
    button.onclick = run || null;
    $('message').hidden = false;
    $('fact-status').textContent = 'Cannot play here';
}

// Controls visibility
function wake() {
    player.classList.remove('idle');
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
        if (!video.paused && $('settings').hidden && !scrubbing && !player.classList.contains('audio-only')) {
            player.classList.add('idle');
        }
    }, 3000);
}

function toggle() {
    if (video.paused) video.play().catch(() => {});
    else video.pause();
}

function skip(seconds) {
    seekTo(position() + seconds);
    const flash = $(seconds < 0 ? 'flash-back' : 'flash-forward');
    flash.classList.add('show');
    clearTimeout(flash.timer);
    flash.timer = setTimeout(() => flash.classList.remove('show'), 500);
}

function fullscreen() {
    if (document.fullscreenElement) return document.exitFullscreen();
    if (player.requestFullscreen) {
        // Android: turn the screen to match the picture
        return player.requestFullscreen().then(() => {
            if (video.videoWidth > video.videoHeight) screen.orientation?.lock?.('landscape').catch(() => {});
        }).catch(() => {});
    }
    video.webkitEnterFullscreen?.();  // iPhone only allows the video element
}

async function pip() {
    try {
        if (document.pictureInPictureElement) await document.exitPictureInPicture();
        else await video.requestPictureInPicture();
    } catch (error) {
        toast('Picture in picture is not available for this video');
    }
}

function theater() {
    $('page').classList.toggle('theater');
    store.set('theater', $('page').classList.contains('theater') ? '1' : '');
}

function setSettings(open) {
    $('settings').hidden = !open;
    player.querySelector('[data-action=settings]').setAttribute('aria-expanded', String(open));
    wake();
}

// Screen lock: playback continues, taps and keys are ignored until the button is held
let locked = false;
let holdTimer = null;
function setLocked(value) {
    locked = value;
    if (value) setSettings(false);
    player.classList.toggle('locked', value);
    $('unlock').hidden = !value;
    if (value) $('unlock').focus({ preventScroll: true });
    else wake();
}
const stopHold = () => { clearTimeout(holdTimer); holdTimer = null; $('unlock').classList.remove('holding'); };
const startHold = () => {
    if (holdTimer) return;
    $('unlock').classList.add('holding');
    holdTimer = setTimeout(() => { stopHold(); setLocked(false); }, 800);
};
$('unlock').addEventListener('pointerdown', startHold);
['pointerup', 'pointerleave', 'pointercancel', 'blur', 'keyup'].forEach((name) => $('unlock').addEventListener(name, stopHold));
$('unlock').addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); startHold(); } });
$('unlock').addEventListener('contextmenu', (event) => event.preventDefault());

function rotate() {
    const degrees = Number($('rotate').value);
    const sideways = degrees % 180 !== 0;
    video.classList.toggle('sideways', sideways);
    // A quarter turn needs the picture sized to the box turned on its side
    video.style.width = sideways ? player.clientHeight + 'px' : '';
    video.style.height = sideways ? player.clientWidth + 'px' : '';
    video.style.transform = (sideways ? 'translate(-50%, -50%) ' : '') + (degrees ? 'rotate(' + degrees + 'deg)' : '');
}
$('rotate').addEventListener('change', rotate);
new ResizeObserver(rotate).observe(player);

let repeatA = null;
let repeatB = null;
$('ab').addEventListener('click', () => {
    if (repeatA === null) repeatA = position();
    else if (repeatB === null && position() > repeatA + 0.5) { repeatB = position(); seekTo(repeatA); }
    else repeatA = repeatB = null;
    $('ab').textContent = repeatA === null ? 'Set A' : repeatB === null ? 'Set B (A ' + formatTime(repeatA) + ')'
        : 'Clear ' + formatTime(repeatA) + '–' + formatTime(repeatB);
});
$('loop').addEventListener('change', () => { video.loop = $('loop').checked && remuxAudio === null; });

const actions = {
    toggle, fullscreen, pip, theater,
    lock: () => setLocked(true),
    timemode: () => { showRemaining = !showRemaining; store.set('remaining', showRemaining ? '1' : ''); updateTime(); },
    back: () => skip(-10),
    forward: () => skip(10),
    mute: () => { video.muted = !video.muted; if (!video.muted && video.volume === 0) video.volume = 0.5; },
    settings: () => setSettings($('settings').hidden),
};
player.querySelectorAll('[data-action]').forEach((button) => button.addEventListener('click', () => {
    if (locked) return;
    actions[button.dataset.action]();
    wake();
}));

// Mouse: click plays, double click is fullscreen. Touch: tap shows controls, double tap seeks.
let lastTap = { time: 0, side: 0 };
let clickTimer = null;
// Only a press that began here counts: releasing after "hold to unlock" must not pause
let pressed = false;
$('gestures').addEventListener('pointerdown', () => { pressed = true; });
$('gestures').addEventListener('pointerup', (event) => {
    const began = pressed;
    pressed = false;
    if (locked || !began) return;
    player.focus({ preventScroll: true });
    if (!$('settings').hidden) return setSettings(false);
    if (event.pointerType === 'mouse') {
        if (event.button !== 0) return;
        if (clickTimer) { clearTimeout(clickTimer); clickTimer = null; return fullscreen(); }
        clickTimer = setTimeout(() => { clickTimer = null; toggle(); wake(); }, 220);
        return;
    }
    const box = player.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width;
    const side = x < 0.4 ? -1 : x > 0.6 ? 1 : 0;
    const now = Date.now();
    if (side && side === lastTap.side && now - lastTap.time < 350) {
        skip(side * 10);
        lastTap = { time: now, side };  // every further tap adds another 10 seconds
        return;
    }
    lastTap = { time: now, side };
    if (player.classList.contains('idle')) wake();
    else if (!video.paused) player.classList.add('idle');
});
player.addEventListener('pointermove', (event) => { if (event.pointerType === 'mouse') wake(); });
$('controls').addEventListener('pointerdown', wake);

// Progress bar: preview the time while dragging, seek on release
seekBar.addEventListener('input', () => {
    scrubbing = true;
    wake();
    const total = duration();
    showTime(seekBar.value / 1000 * total, total);
    seekBar.style.setProperty('--played', seekBar.value / 10 + '%');
});
seekBar.addEventListener('change', () => {
    scrubbing = false;
    seekTo(seekBar.value / 1000 * duration());
    wake();
});

$('volume').addEventListener('input', (event) => {
    video.volume = Number(event.target.value);
    video.muted = video.volume === 0;
});
video.addEventListener('volumechange', () => {
    const silent = video.muted || video.volume === 0;
    player.classList.toggle('muted', silent);
    $('volume').value = silent ? 0 : video.volume;
    $('volume').style.setProperty('--played', $('volume').value * 100 + '%');
    store.set('volume', video.volume);
    store.set('muted', video.muted ? '1' : '');
});

function setSpeed(value) {
    $('speed').value = value;
    video.playbackRate = video.defaultPlaybackRate = Number(value);
    store.set('speed', value);
}
$('speed').addEventListener('change', (event) => setSpeed(event.target.value));

// ── Video events ─────────────────────────────────────────────────────────────
const status = (text) => { $('fact-status').textContent = text; };
const settled = () => { player.classList.remove('loading', 'buffering'); };

video.addEventListener('loadedmetadata', () => {
    if (pendingSeek !== null) {
        video.currentTime = Math.min(pendingSeek, video.duration || pendingSeek);
        pendingSeek = null;
    }
    if (video.videoHeight) $('quality').textContent = 'Original ' + video.videoWidth + '×' + video.videoHeight;
    updateTime();
});
video.addEventListener('loadeddata', () => { settled(); status(video.paused ? 'Ready' : 'Playing'); });
video.addEventListener('canplay', () => { settled(); if (video.paused) status('Ready'); });
video.addEventListener('playing', () => { retries = 0; settled(); player.classList.add('playing'); status('Playing'); wake(); });
video.addEventListener('pause', () => { player.classList.remove('playing'); status('Paused'); savePosition(); wake(); });
video.addEventListener('ended', () => {
    // video.loop covers the original file; converted audio has to be restarted here
    if ($('loop').checked || repeatB !== null) {
        seekTo(repeatB !== null ? repeatA : 0);
        video.play().catch(() => {});
        return;
    }
    store.remove(positionKey); status('Finished'); wake();
});
video.addEventListener('waiting', () => { player.classList.add('buffering'); $('spinner-text').textContent = 'Buffering'; status('Buffering'); });
video.addEventListener('seeking', () => { if (!player.classList.contains('loading')) { player.classList.add('buffering'); $('spinner-text').textContent = 'Seeking'; } });
video.addEventListener('seeked', () => { settled(); updateTime(); });
video.addEventListener('progress', () => updateTime());
video.addEventListener('durationchange', () => updateTime());
video.addEventListener('timeupdate', () => {
    if (pendingSeek !== null) return;
    if (repeatB !== null && position() >= repeatB) return seekTo(repeatA);
    updateTime();
    if (Date.now() - lastSaved > 5000) { lastSaved = Date.now(); savePosition(); }
});
addEventListener('pagehide', savePosition);

video.addEventListener('error', () => {
    const error = video.error;
    if (!error) return;
    // Network drop: reload at the same place, a few times
    if (error.code === MediaError.MEDIA_ERR_NETWORK && retries < 3) {
        retries += 1;
        const at = position();
        toast('Connection lost. Retrying (' + retries + ' of 3)');
        setTimeout(() => remuxAudio === null ? load(directUrl, at, true) : loadRemux(at, true), 1000 * retries);
        return;
    }
    if (error.code === MediaError.MEDIA_ERR_NETWORK) {
        fail('The connection keeps failing.', 'Try again', () => { retries = 0; load(directUrl, position(), true); });
    } else {
        fail('This browser cannot play this file\'s format. Download it, or open it in VLC or MX Player.');
    }
});

// ── Keyboard ─────────────────────────────────────────────────────────────────
document.addEventListener('keydown', (event) => {
    if (locked || event.ctrlKey || event.metaKey || event.altKey) return;
    const tag = event.target.tagName;
    if (tag === 'SELECT' || tag === 'TEXTAREA' || (tag === 'INPUT' && event.target.type !== 'range')) return;
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    if ((key === ' ' || key === 'Enter') && (tag === 'BUTTON' || tag === 'A')) return;  // activates the control
    const speeds = Array.from($('speed').options, (o) => o.value);
    const step = (by) => setSpeed(speeds[clamp(speeds.indexOf($('speed').value) + by, 0, speeds.length - 1)]);
    const map = {
        ' ': toggle, k: toggle,
        ArrowLeft: () => skip(-10), j: () => skip(-10),
        ArrowRight: () => skip(10), l: () => skip(10),
        ArrowUp: () => { video.muted = false; video.volume = clamp(video.volume + 0.1, 0, 1); },
        ArrowDown: () => { video.volume = clamp(video.volume - 0.1, 0, 1); },
        m: actions.mute, f: fullscreen, t: theater, p: pip,
        c: () => {
            const list = $('subtitles');
            list.selectedIndex = (list.selectedIndex + 1) % list.options.length;
            list.dispatchEvent(new Event('change'));
            toast('Subtitles: ' + list.options[list.selectedIndex].text);
        },
        '<': () => step(-1), '>': () => step(1),
        Home: () => seekTo(0), End: () => seekTo(duration()),
        Escape: () => setSettings(false),
    };
    if (/^[0-9]$/.test(key)) map[key] = () => seekTo(duration() * Number(key) / 10);
    if (!map[key]) return;
    event.preventDefault();
    map[key]();
    wake();
});
document.addEventListener('pointerdown', (event) => {
    if (!$('settings').hidden && !player.contains(event.target)) setSettings(false);
});

// ── Subtitles: one text track, cues shifted to match the stream's start time ──
let cues = [];
let textTrack = null;
const loadedSubtitles = new Map();   // option value -> cues
let subtitleRequest = 0;
let subtitleDelay = 0;

player.querySelectorAll('[data-delay]').forEach((button) => button.addEventListener('click', () => {
    const step = Number(button.dataset.delay);
    subtitleDelay = step ? clamp(Math.round((subtitleDelay + step) * 10) / 10, -10, 10) : 0;
    $('sub-delay').textContent = (subtitleDelay > 0 ? '+' : '') + subtitleDelay.toFixed(1) + 's';
    refreshCues();
}));

const cueStyle = document.head.appendChild(document.createElement('style'));
function styleCues() {
    cueStyle.textContent = '#video::cue { font-size: ' + $('sub-size').value + '; color: ' + $('sub-color').value
        + '; background: ' + $('sub-bg').value + '; }';
}
for (const id of ['sub-size', 'sub-color', 'sub-bg', 'sub-pos']) {
    const saved = store.get(id);
    if (saved && [...$(id).options].some((o) => o.value === saved)) $(id).value = saved;
    $(id).addEventListener('change', () => { store.set(id, $(id).value); styleCues(); refreshCues(); });
}
styleCues();

function parseSubtitles(text) {
    const time = /(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})/g;
    const result = [];
    for (const block of text.replace(/\r/g, '').split(/\n{2,}/)) {
        const lines = block.split('\n');
        const at = lines.findIndex((line) => line.includes('-->'));
        if (at < 0) continue;
        const stamps = [...lines[at].matchAll(time)].slice(0, 2)
            .map((m) => (+(m[1] || 0)) * 3600 + +m[2] * 60 + +m[3] + +m[4].padEnd(3, '0') / 1000);
        const body = lines.slice(at + 1).join('\n').replace(/<[^>]*>|\{\\[^}]*\}/g, '').trim();
        if (stamps.length === 2 && body) result.push({ start: stamps[0], end: stamps[1], text: body });
    }
    return result;
}

function refreshCues() {
    if (!textTrack) {
        if (!cues.length) return;
        textTrack = video.addTextTrack('subtitles', 'Subtitles');
    }
    textTrack.mode = 'hidden';
    Array.from(textTrack.cues || []).forEach((cue) => textTrack.removeCue(cue));
    for (const item of cues) {
        const end = item.end + subtitleDelay - offset;
        if (end <= 0) continue;
        const cue = new VTTCue(Math.max(item.start + subtitleDelay - offset, 0), end, item.text);
        cue.line = Number($('sub-pos').value);  // -4 is just above the control bar
        textTrack.addCue(cue);
    }
    textTrack.mode = cues.length ? 'showing' : 'disabled';
}

async function fetchEmbedded(index, request) {
    for (let attempt = 0; attempt < 300; attempt++) {
        const response = await fetch('/subs/' + code + '/' + index);
        if (request !== subtitleRequest) return null;
        if (response.status === 200) return parseSubtitles(await response.text());
        if (response.status !== 202 && response.status !== 503) throw new Error('HTTP ' + response.status);
        if (attempt === 0) toast('Preparing subtitles. Large files take a while.');
        await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    throw new Error('timed out');
}

$('subtitles').addEventListener('change', async (event) => {
    const value = event.target.value;
    const request = ++subtitleRequest;
    cues = [];
    refreshCues();
    if (!value) return;
    try {
        const found = loadedSubtitles.get(value) || await fetchEmbedded(value.slice(2), request);
        if (!found || request !== subtitleRequest) return;
        loadedSubtitles.set(value, found);
        cues = found;
        refreshCues();
        $('toast').hidden = true;
    } catch (error) {
        event.target.value = '';
        toast('Could not load these subtitles');
    }
});

$('subtitle-file').addEventListener('change', async (event) => {
    const chosen = event.target.files[0];
    if (!chosen) return;
    if (chosen.size > 8 * 1024 * 1024) return toast('That subtitle file is too large');
    const bytes = await chosen.arrayBuffer();
    let text;
    try {
        text = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    } catch {
        text = new TextDecoder('windows-1252').decode(bytes);
    }
    const found = parseSubtitles(text);
    if (!found.length) return toast('No subtitles found in that file');
    const value = 'file:' + chosen.name;
    loadedSubtitles.set(value, found);
    $('subtitles').add(new Option(chosen.name, value));
    $('subtitles').value = value;
    $('subtitles').dispatchEvent(new Event('change'));
    toast('Subtitles loaded: ' + chosen.name);
});

// ── Tracks reported by the server (only what the file really contains) ────────
function useAudio(value) {
    const at = position();
    const play = !video.paused;
    if (value === 'direct') {
        remuxAudio = null;
        offset = 0;
        load(directUrl, at, play);
        refreshCues();
    } else {
        remuxAudio = Number(value);
        loadRemux(at, play);
    }
}
$('audio').addEventListener('change', (event) => useAudio(event.target.value));

async function loadTracks() {
    try {
        const response = await fetch('/api/tracks/' + code);
        if (!response.ok) throw new Error('HTTP ' + response.status);
        tracks = await response.json();
        if (tracks.error) throw new Error(tracks.error);
    } catch (error) {
        console.debug('Track loading failed', error);
        $('fact-audio').textContent = 'Unknown';
        return;
    }
    const audio = tracks.audio_tracks || [];
    $('fact-audio').textContent = audio.length ? audio.map((t) => t.label).join(', ') : 'None';
    updateTime();

    const first = audio[0];
    const silentInBrowser = first && !BROWSER_AUDIO.includes(first.codec);
    if (audio.length > 1 || silentInBrowser) {
        const select = $('audio');
        select.add(new Option('Original file (' + first.label + ')', 'direct'));
        audio.forEach((track) => {
            // Track 0 is what the original file already plays, unless it needs converting
            if (track.audio_index > 0 || silentInBrowser) select.add(new Option(track.label, track.audio_index));
        });
        $('audio-row').hidden = false;
    }
    if (silentInBrowser) {
        toast(first.codec.toUpperCase() + ' audio may be silent in this browser', 'Convert audio', () => {
            $('audio').value = '0';
            useAudio('0');
        });
    }
    (tracks.subtitle_tracks || []).filter((t) => t.text).forEach((track) => {
        const name = track.title || (track.language !== 'und' ? track.language.toUpperCase() : 'Track ' + (track.subtitle_index + 1));
        $('subtitles').add(new Option(name + ' (in file)', 'e:' + track.subtitle_index));
    });
}

// ── Start ────────────────────────────────────────────────────────────────────
video.volume = clamp(Number(store.get('volume') ?? 1) || 0, 0, 1);
video.muted = store.get('muted') === '1';
if (store.get('speed') && [...$('speed').options].some((o) => o.value === store.get('speed'))) $('speed').value = store.get('speed');
if (store.get('theater')) $('page').classList.add('theater');
if (document.pictureInPictureEnabled && !player.classList.contains('audio-only')) $('pip').hidden = false;

const saved = Number(store.get(positionKey)) || 0;
load(directUrl, saved, false);
if (saved) {
    toast('Resuming at ' + formatTime(saved), 'Start over', () => { store.remove(positionKey); seekTo(0); });
}
loadTracks();
})();
