import { Platform, Vibration } from 'react-native';
import { useSettingsStore } from '../store/useSettingsStore';

let beepPlayer = null;
let errorPlayer = null;

// Require sound assets directly for bundler
const beepAsset = require('../../assets/sounds/scanner_beep.wav');
const errorAsset = require('../../assets/sounds/scanner_error.wav');

let expoAudio = null;
try {
  expoAudio = require('expo-audio');
} catch (_) {}

let webAudioCtx = null;

function playWebBeep(freq = 1800, duration = 0.08) {
  try {
    if (typeof window === 'undefined') return;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    if (!webAudioCtx || webAudioCtx.state === 'closed') {
      webAudioCtx = new AudioCtx();
    }
    if (webAudioCtx.state === 'suspended') {
      webAudioCtx.resume().catch(() => {});
    }
    const osc = webAudioCtx.createOscillator();
    const gain = webAudioCtx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(freq, webAudioCtx.currentTime);
    gain.gain.setValueAtTime(0.4, webAudioCtx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, webAudioCtx.currentTime + duration);
    osc.connect(gain);
    gain.connect(webAudioCtx.destination);
    osc.start();
    osc.stop(webAudioCtx.currentTime + duration);
  } catch (_) {}
}

async function getBeepPlayer() {
  if (beepPlayer) return beepPlayer;
  if (!expoAudio?.createAudioPlayer) return null;
  try {
    beepPlayer = expoAudio.createAudioPlayer(beepAsset);
    return beepPlayer;
  } catch (e) {
    console.warn('Failed to initialize scanner beep player:', e);
    return null;
  }
}

async function getErrorPlayer() {
  if (errorPlayer) return errorPlayer;
  if (!expoAudio?.createAudioPlayer) return null;
  try {
    errorPlayer = expoAudio.createAudioPlayer(errorAsset);
    return errorPlayer;
  } catch (e) {
    console.warn('Failed to initialize scanner error player:', e);
    return null;
  }
}

export const initSoundPlayers = async () => {
  if (Platform.OS === 'web') return;
  try {
    await getBeepPlayer();
    await getErrorPlayer();
  } catch (_) {}
};

let isBeepPlaying = false;
let isErrorPlaying = false;

export const playScanBeep = async () => {
  try {
    const isBeepEnabled = useSettingsStore.getState().isBeepEnabled;
    if (isBeepEnabled === false) return;

    // Trigger haptic vibration feedback
    try {
      Vibration.vibrate(40);
    } catch (_) {}

    // Web audio synthesis
    if (Platform.OS === 'web') {
      playWebBeep(1800, 0.08);
      return;
    }

    if (isBeepPlaying) return;
    isBeepPlaying = true;

    // Native audio playback with non-blocking error handling
    getBeepPlayer().then(player => {
      if (player) {
        try {
          player.seekTo(0).catch(() => {});
        } catch (_) {}
        player.play();
      }
    }).catch(() => {}).finally(() => {
      setTimeout(() => { isBeepPlaying = false; }, 120);
    });
  } catch (err) {
    isBeepPlaying = false;
  }
};

export const playScanError = async () => {
  try {
    const isBeepEnabled = useSettingsStore.getState().isBeepEnabled;
    if (isBeepEnabled === false) return;

    // Trigger double vibration for error
    try {
      Vibration.vibrate([0, 80, 50, 80]);
    } catch (_) {}

    // Web audio synthesis
    if (Platform.OS === 'web') {
      playWebBeep(380, 0.1);
      setTimeout(() => playWebBeep(380, 0.1), 160);
      return;
    }

    if (isErrorPlaying) return;
    isErrorPlaying = true;

    // Native audio playback with non-blocking error handling
    getErrorPlayer().then(player => {
      if (player) {
        try {
          player.seekTo(0).catch(() => {});
        } catch (_) {}
        player.play();
      }
    }).catch(() => {}).finally(() => {
      setTimeout(() => { isErrorPlaying = false; }, 200);
    });
  } catch (err) {
    isErrorPlaying = false;
  }
};
