// The embedded YouTube or Twitch player, behind one small interface (load, time, duration, seek,
// toggle). The platforms' scripts load on first use.

import { formatTime } from "/common.js";

const SCRIPTS = {
  youtube: "https://www.youtube.com/iframe_api",
  twitch: "https://player.twitch.tv/js/embed/v1.js",
};
const loading = {};

function loadScript(platform) {
  loading[platform] ||= new Promise((resolve, reject) => {
    const tag = document.createElement("script");
    tag.src = SCRIPTS[platform];
    if (platform === "youtube") window.onYouTubeIframeAPIReady = resolve;
    else tag.onload = resolve;
    tag.onerror = () => reject(new Error(`could not load ${tag.src} (offline, or blocked by an extension?)`));
    document.head.append(tag);
  });
  return loading[platform];
}

export class Player {
  /** box: the element the player goes in. onError(message): shown to the user. */
  constructor(box, onError) {
    this.box = box;
    this.onError = onError;
    this.p = null; // the platform's player object
    this.platform = null;
    this.ready = false;
    this.shown = null; // video ID the player was last told to show
    this.want = null; // {id, t}: the latest load asked for
    this.target = null; // {t, at}: a seek on its way (the player reports the old time meanwhile)
    this.holding = 0; // Twitch: the timer of holdSeek
  }

  /** Show a video at t seconds (the same video: just seek). */
  async load(platform, id, t = 0) {
    t = Math.max(0, Math.floor(t));
    const want = (this.want = { id, t });
    if (this.p && this.ready && this.shown === id) {
      this.seek(t);
      return;
    }
    try {
      await loadScript(platform);
    } catch (e) {
      this.onError(e.message);
      return;
    }
    if (this.want !== want) return; // a newer load came meanwhile
    if (!this.p) this.create(platform, id, t);
    else if (this.ready) this.switchTo(id, t);
    // else: onReady shows this.want
  }

  create(platform, id, t) {
    this.platform = platform;
    this.shown = id;
    this.startAt = t;
    const el = document.createElement("div");
    this.box.replaceChildren(el);
    if (platform === "youtube") {
      this.p = new YT.Player(el, {
        videoId: id,
        playerVars: { start: t, rel: 0, origin: location.origin },
        events: {
          onReady: () => this.onReady(),
          onError: (e) => this.onError(`YouTube error ${e.data}${[101, 150].includes(e.data) ? ": embedding refused by the owner" : ""}`),
        },
      });
    } else {
      this.p = new Twitch.Player(el, {
        video: id, time: formatTime(t), autoplay: false, width: "100%", height: "100%", parent: [location.hostname],
      });
      this.p.addEventListener(Twitch.Player.READY, () => this.onReady());
    }
  }

  onReady() {
    this.ready = true;
    if (this.want.id !== this.shown) this.switchTo(this.want.id, this.want.t);
    else if (this.platform === "twitch") this.holdSeek(this.want.id, this.want.t);
    else if (this.want.t !== this.startAt) this.seek(this.want.t);
  }

  switchTo(id, t) {
    this.shown = id;
    this.target = { t, at: Date.now() };
    if (this.platform === "youtube") {
      this.p.loadVideoById({ videoId: id, startSeconds: t });
      return;
    }
    this.p.setVideo(id);
    this.holdSeek(id, t);
  }

  /** Twitch: seek to t once the video is loaded, again until it holds (10 s at most). Its
   * setVideo ignores a timestamp while paused, and goes back to 0 while the video loads. */
  holdSeek(id, t) {
    clearInterval(this.holding);
    if (!t) return;
    let ok = 0;
    let tries = 0;
    this.holding = setInterval(() => {
      if (this.shown !== id || ++tries > 40) {
        clearInterval(this.holding);
        return;
      }
      if (String(this.p.getVideo()).replace(/^v/, "") !== id || this.p.getPlayerState().playback === "Idle") return;
      if (Math.abs(this.p.getCurrentTime() - t) > 1.5) {
        ok = 0;
        this.p.seek(t);
      } else if (++ok >= 2) {
        clearInterval(this.holding);
      }
    }, 250);
  }

  /** Current time in seconds (before the player is ready: where it will start). While a seek
   * is on its way, its target: so → pressed 3 times quickly moves 15 s, not 5. */
  time() {
    if (!this.ready) return this.want ? this.want.t : 0;
    const now = this.p.getCurrentTime?.() ?? 0;
    const target = this.target;
    if (target && Math.abs(now - target.t) > 1.5 && Date.now() - target.at < 10000) return target.t;
    this.target = null;
    return now;
  }

  duration() {
    return this.ready ? this.p.getDuration?.() || 0 : 0;
  }

  seek(t) {
    t = Math.max(0, t);
    if (!this.ready) {
      if (this.want) this.want.t = Math.floor(t);
      return;
    }
    clearInterval(this.holding); // a new seek wins over a part switch's
    this.target = { t, at: Date.now() };
    if (this.platform === "youtube") this.p.seekTo(t, true);
    else this.p.seek(t);
  }

  /** Mute or unmute; returns whether it is muted now. */
  toggleMute() {
    if (!this.ready) return null;
    const was = this.platform === "youtube" ? this.p.isMuted() : this.p.getMuted();
    if (this.platform === "youtube") {
      if (was) this.p.unMute();
      else this.p.mute();
    } else this.p.setMuted(!was);
    return !was;
  }

  toggle() {
    if (!this.ready) return;
    if (this.platform === "youtube") {
      if (this.p.getPlayerState() === YT.PlayerState.PLAYING) this.p.pauseVideo();
      else this.p.playVideo();
    } else {
      // isPaused() is false in Twitch's first "Ready" state, before anything played: use the state
      if (["Playing", "Buffering"].includes(this.p.getPlayerState().playback)) this.p.pause();
      else this.p.play();
    }
  }
}
