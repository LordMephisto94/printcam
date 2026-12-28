import {VideoRTC} from './video-rtc.js';
import {delivered, restarted, apartMs} from './sync.js';

// go2rtc's player with our own states: it tells the page whether the
// camera is connecting, actually playing, or reconnecting.
class CamPlayer extends VideoRTC {
  constructor() {
    super();
    this.mode = 'mse,hls';        // no WebRTC: nothing is opened on the home network
    this.media = 'video';
    this.visibilityCheck = true;  // pause the stream while the tab is hidden
    this.RECONNECT_TIMEOUT = 5000;
    this.state = '';
  }

  oninit() {
    super.oninit();
    const v = this.video;
    v.controls = false;
    v.muted = true;
    v.autoplay = true;
    v.setAttribute('aria-hidden', 'true');
    v.addEventListener('playing', () => { clearTimeout(this.gap); this.setState('live'); });
    // Webcams with few frames a second run dry for a moment all the time: only a real gap is worth showing.
    v.addEventListener('waiting', () => {
      this.stalls = (this.stalls || 0) + 1;
      clearTimeout(this.gap);
      this.gap = setTimeout(() => { if (this.state === 'live' && v.readyState < 3) this.setState('buffering'); }, 1000);
    });
    v.addEventListener('delivered', (e) => delivered(this, e.detail));
    this.watchFrames();
    v.addEventListener('error', () => {
      const e = v.error;
      this.report(`video error ${e ? e.code : '?'}: ${e && e.message ? e.message : 'no message'}`);
    });
  }

  // Send player problems to the owner's log (rate-limited on the server).
  report(msg) {
    const cam = new URL(this.wsURL || 'ws://x/?src=').searchParams.get('src');
    fetch('/api/clientlog', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({cam, msg: `${msg} [${navigator.userAgent.match(/(Firefox|Chrome|Safari)\/[\d.]+/)?.[0] || 'browser'}]`})}).catch(() => {});
  }

  // Honest "Live": count frames that actually reach the screen. If none arrive
  // for 2.5 s while the tile is visible, call it frozen and reconnect.
  watchFrames() {
    const v = this.video;
    this.shown = 0;
    this.lastFrameAt = performance.now();
    this.visible = true;
    if ('IntersectionObserver' in window) {
      new IntersectionObserver((es) => { this.visible = es[0].isIntersecting; }).observe(this);
    }
    if (!v.requestVideoFrameCallback) return;  // older browsers: fall back to the browser's own state
    const tick = (now, meta) => {
      if (this.lastMediaTime !== undefined && meta.mediaTime < this.lastMediaTime - 0.5) this.backwards = (this.backwards || 0) + 1;
      this.lastMediaTime = meta.mediaTime;
      this.shown++;
      this.lastFrameAt = performance.now();
      if (this.state === 'frozen' || this.state === 'buffering') this.setState('live');
      v.requestVideoFrameCallback(tick);
    };
    v.requestVideoFrameCallback(tick);
    this.watchdog = setInterval(() => {
      if (!this.isConnected) { clearInterval(this.watchdog); return; }
      if (this.state !== 'live' || document.hidden || !this.visible) { this.lastFrameAt = Math.max(this.lastFrameAt, performance.now() - 1000); return; }
      if (performance.now() - this.lastFrameAt > 2500) {
        this.freezes = (this.freezes || 0) + 1;
        this.setState('frozen');
        this.report('picture stopped updating for 2.5 s while playing; reconnecting');
        this.lastFrameAt = performance.now();
        if (this.ws) this.ws.close();
      }
    }, 500);
  }

  // Playback numbers measured on the viewer's device, sent with the heartbeat.
  stats() {
    const v = this.video;
    if (!v) return null;
    const q = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : {};
    const b = v.buffered;
    const s = {
      state: this.state, hd: !!this.hd, frames: this.video.requestVideoFrameCallback ? this.shown : (q.totalVideoFrames || 0),
      dropped: q.droppedVideoFrames || 0, freezes: this.freezes || 0, backwards: this.backwards || 0,
      behind: b.length ? +(b.end(b.length - 1) - v.currentTime).toFixed(2) : null,
      stalls: this.stalls || 0, reconnects: this.reconnects || 0, apart: apartMs(),
    };
    const prev = this.prevStats || {frames: s.frames, dropped: s.dropped, stalls: s.stalls, reconnects: s.reconnects, freezes: s.freezes, backwards: s.backwards, t: performance.now() - 10000};
    const secs = (performance.now() - prev.t) / 1000;
    const out = {...s, fps: +((s.frames - prev.frames) / secs).toFixed(1), new_dropped: s.dropped - prev.dropped,
      new_stalls: s.stalls - prev.stalls, new_reconnects: s.reconnects - prev.reconnects,
      new_freezes: s.freezes - prev.freezes, new_backwards: s.backwards - prev.backwards};
    this.prevStats = {...s, t: performance.now()};
    return out;
  }

  setState(s) {
    if (this.state === s) return;
    this.state = s;
    this.dispatchEvent(new CustomEvent('camstate', {detail: s}));
  }

  onconnect() {
    const started = super.onconnect();
    if (started) { restarted(this); this.setState('connecting'); }
    return started;
  }

  onopen() {
    const modes = super.onopen();
    this.onmessage['state'] = (msg) => { if (msg.type === 'error') this.setState('error'); };
    return modes;
  }

  onclose() {
    if (this.state === 'live' || this.state === 'buffering') {
      const v = this.video;
      const b = v.buffered;
      const lag = b.length ? (b.end(b.length - 1) - v.currentTime).toFixed(1) : 'n/a';
      this.report(`stream closed while ${this.state}, ${lag}s behind live, readyState ${v.readyState}`);
    }
    this.reconnects = (this.reconnects || 0) + 1;
    const again = super.onclose();
    this.setState(again ? 'reconnecting' : 'paused');
    return again;
  }

  stop() {
    this.ondisconnect();
    this.remove();
  }
}

customElements.define('cam-player', CamPlayer);

// go2rtc's player reports MSE failures with console.error/warn; forward those too.
let forwarded = 0;
for (const level of ['error', 'warn']) {
  const orig = console[level].bind(console);
  console[level] = (...args) => {
    orig(...args);
    if (forwarded >= 10) return;
    const text = args.map((a) => (a instanceof Error ? `${a.name}: ${a.message}` : typeof a === 'object' ? JSON.stringify(a) : String(a))).join(' ').slice(0, 250);
    forwarded++;
    fetch('/api/clientlog', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({cam: null, msg: `console.${level}: ${text}`})}).catch(() => {});
  };
}
