import React, { useState, useEffect, useRef, useCallback } from 'react';
import { 
  View, 
  Text, 
  StyleSheet, 
  TouchableOpacity, 
  ActivityIndicator, 
  Vibration, 
  StatusBar, 
  Linking, 
  TextInput,
  AppState,
  Alert,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { CameraView, useCameraPermissions } from 'expo-camera';
import { useIsFocused } from '@react-navigation/native';
import { 
  ArrowLeft, 
  SwitchCamera, 
  Zap, 
  ZapOff, 
  CheckCircle2, 
  AlertCircle, 
  AlertTriangle, 
  ScanBarcode, 
  Camera, 
  Sparkles,
  RefreshCw
} from 'lucide-react-native';
import { storeApi, getActiveStoreId, updateApiUrl } from '../api/client';
import { useToastStore } from '../store/useToastStore';
import { Platform } from 'react-native';
import { useAuthStore } from '../store/useAuthStore';
import { useSettingsStore } from '../store/useSettingsStore';
import { resolveStoreAppAccess } from '../config/rbac';
import { useServerStatusStore } from '../store/useServerStatusStore';
import { usePosDisplayStore } from '../store/usePosDisplayStore';
import CameraZoomBar from '../components/CameraZoomBar';
import { playScanBeep, playScanError } from '../utils/soundService';
import { BarcodeStabilizer, validateBarcode } from '../utils/barcodeValidator';

// Full barcode settings: retail, cartons, QR and warehouse barcodes
const BARCODE_SETTINGS = {
  barcodeTypes: ['ean13', 'ean8', 'upc_a', 'upc_e', 'qr', 'code128', 'code39', 'code93', 'codabar', 'itf14'],
};

export default function PosScannerPage({ navigation, route }) {
  const isFocused = useIsFocused();
  const isPairMode = Boolean(route?.params?.pairMode);
  const globalScannerMode = useSettingsStore(state => state.scannerMode);
  const setGlobalScannerMode = useSettingsStore(state => state.setScannerMode);
  const globalScanMethod = useSettingsStore(state => state.scanMethod);
  const setGlobalScanMethod = useSettingsStore(state => state.setScanMethod);
  const counterName = useSettingsStore(state => state.counterName) || 'Counter 1';
  const setCounterName = useSettingsStore(state => state.setCounterName);
  const dynamicCounters = useSettingsStore(state => state.counters);
  const setCounters = useSettingsStore(state => state.setCounters);
  const deviceId = useAuthStore(state => state.deviceId);
  const pairingSession = useAuthStore(state => state.pairingSession);
  const isPaired = Boolean(deviceId);
  const authUser = useAuthStore(state => state.user);
  const canSwitchCounter = resolveStoreAppAccess(authUser).canSwitchCounter;
  const counterNameRef = useRef(counterName);
  counterNameRef.current = counterName;
  const [scannedCount, setScannedCount] = useState(0);
  const COUNTER_CHOICES = Array.isArray(dynamicCounters) && dynamicCounters.length > 0 ? dynamicCounters : [counterName];
  const isGlobalServerOffline = useServerStatusStore(state => state.isServerOffline);
  const isQrModalVisible = usePosDisplayStore(state => state.isModalVisible);

  const [currentMode, setCurrentMode] = useState(globalScannerMode || 'CAMERA');
  const [scanMethod, setScanMethod] = useState(globalScanMethod || 'TRIGGER'); // Default: 'TRIGGER' (Button Mode)
  const [laserInput, setLaserInput] = useState('');
  const laserInputRef = useRef(null);

  const [permission, requestPermission] = useCameraPermissions();

  const [facing, setFacing] = useState('back');
  const [zoom, setZoom] = useState(0);
  const [torch, setTorch] = useState(false);
  const [scanStatus, setScanStatus] = useState(null); // null, 'success', 'error'
  const [errorMessage, setErrorMessage] = useState('');
  const [lastScanned, setLastScanned] = useState('');
  const [isServerOnline, setIsServerOnline] = useState(!isGlobalServerOffline);
  const [isArmed, setIsArmed] = useState(false);
  const [isScreenReady, setIsScreenReady] = useState(false);
  const [isCameraReady, setIsCameraReady] = useState(false);
  const [isAppActive, setIsAppActive] = useState(AppState.currentState === 'active');
  const [cameraSessionKey, setCameraSessionKey] = useState(0);
  const [cameraStalled, setCameraStalled] = useState(false);
  const [cameraError, setCameraError] = useState(null);

  // High-frequency refs to guarantee 60 FPS without double scans
  const latestDetectedBarcodeRef = useRef('');
  const latestDetectedTimeRef = useRef(0);
  const isTriggerLockedRef = useRef(false);
  const armedTimeoutRef = useRef(null);
  const statusResetTimerRef = useRef(null);
  const autoRetriedSessionRef = useRef(false);
  const recentCameraScansRef = useRef(new Map());
  const scanQueueRef = useRef([]);
  const inFlightScansRef = useRef(new Set());
  const isSendingScanRef = useRef(false);
  const isArmedRef = useRef(false);
  const isMountedRef = useRef(true);
  const scanMethodRef = useRef(scanMethod);
  scanMethodRef.current = scanMethod;
  const stabilizerRef = useRef(null);
  if (!stabilizerRef.current) {
    stabilizerRef.current = new BarcodeStabilizer({
      minMatchesForNonGs1: 2,
      frameWindowMs: 700,
      duplicateCooldownMs: 900,
    });
  }

  const canMountCamera = isFocused && currentMode === 'CAMERA' && isScreenReady && isAppActive && !isQrModalVisible && !cameraError;

  // Release CameraX cleanly when app goes background / screen locks, and remount on return
  useEffect(() => {
    const sub = AppState.addEventListener('change', (nextState) => {
      const active = nextState === 'active';
      setIsAppActive(active);
      if (!active) {
        setIsCameraReady(false);
        setCameraStalled(false);
      } else if (isFocused && currentMode === 'CAMERA') {
        setCameraError(null);
        setIsCameraReady(false);
        setCameraStalled(false);
        autoRetriedSessionRef.current = false;
        isSendingScanRef.current = false;
        inFlightScansRef.current.clear();
        scanQueueRef.current = [];
        setCameraSessionKey((k) => k + 1);
      }
    });
    return () => sub.remove();
  }, [isFocused, currentMode]);

  // Safe Android surface settlement: ensures window transition / QR modal finishes before CameraX mounts
  useEffect(() => {
    let timer;
    if (isFocused && currentMode === 'CAMERA' && isAppActive && !isQrModalVisible) {
      setIsCameraReady(false);
      setCameraStalled(false);
      timer = setTimeout(() => {
        setCameraSessionKey((k) => k + 1);
        setIsScreenReady(true);
      }, 260);
    } else {
      setIsScreenReady(false);
      setIsCameraReady(false);
      setCameraStalled(false);
      setCameraError(null);
      isArmedRef.current = false;
      setIsArmed(false);
      if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
      if (stabilizerRef.current) {
        stabilizerRef.current.reset();
        stabilizerRef.current.clearCooldown();
      }
    }
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [isFocused, currentMode, isAppActive, isQrModalVisible]);

  // Watchdog: if CameraX stalls on a black surface without calling onCameraReady, auto-remount once then expose Retry
  useEffect(() => {
    if (!canMountCamera || isCameraReady) return;
    const watchdog = setTimeout(() => {
      if (!autoRetriedSessionRef.current) {
        autoRetriedSessionRef.current = true;
        setCameraSessionKey((k) => k + 1);
      } else {
        setCameraStalled(true);
      }
    }, 2800);
    return () => clearTimeout(watchdog);
  }, [canMountCamera, isCameraReady, cameraSessionKey]);

  // Request camera permission when entering camera mode if not yet granted
  useEffect(() => {
    if (isFocused && currentMode === 'CAMERA') {
      if (!permission) {
        requestPermission().catch((e) => console.warn('Camera permission request error:', e));
      } else if (!permission.granted && permission.canAskAgain) {
        requestPermission().catch((e) => console.warn('Camera permission request error:', e));
      }
    }
  }, [isFocused, currentMode, permission]);

  // Sync with global server status store
  useEffect(() => {
    setIsServerOnline(!isGlobalServerOffline);
  }, [isGlobalServerOffline]);

  // Sync with global setting changes
  useEffect(() => {
    if (isPairMode) {
      setCurrentMode('CAMERA');
    } else if (globalScannerMode) {
      setCurrentMode(globalScannerMode);
    }
  }, [globalScannerMode, isPairMode]);

  useEffect(() => {
    if (globalScanMethod) {
      setScanMethod(globalScanMethod);
    }
  }, [globalScanMethod]);

  // Connection check + 20s device heartbeat (keeps Online / Last Seen & Admin counter lock synced)
  useEffect(() => {
    isMountedRef.current = true;

    const sendHeartbeat = () => {
      const userStore = getActiveStoreId();
      const devId = useAuthStore.getState().deviceId || '';
      const curSess = useAuthStore.getState().pairingSession || {};
      storeApi.post('/orders/pos_remote_scan/', {
        barcode: 'PING',
        store_id: userStore,
        counter_name: counterNameRef.current,
        terminal_id: curSess.terminal_id || '',
        session_id: curSess.session_id || '',
        device_id: devId,
        light: true,
      }, { timeout: 5000, validateStatus: () => true })
        .then((res) => {
          if (!isMountedRef.current) return;
          if (res.status === 403 && res.data?.revoked) {
            useAuthStore.getState().clearPairing();
            useToastStore.getState().showToast('Phone unpaired by Admin. Scan Pairing QR on PC.', 'error');
            setIsServerOnline(false);
            return;
          }
          setIsServerOnline(res.status < 500);
          const assigned = res.data?.assigned_counter;
          if (assigned && assigned !== counterNameRef.current) {
            setCounterName(assigned);
            useToastStore.getState().showToast(`Moved to ${assigned} by Admin`, 'info');
          }
          if (Array.isArray(res.data?.counters) && res.data.counters.length > 0) {
            setCounters(res.data.counters);
          }
        })
        .catch(() => {
          if (isMountedRef.current) setIsServerOnline(false);
        });
    };

    sendHeartbeat();
    const hbInterval = setInterval(() => {
      if (AppState.currentState === 'active') sendHeartbeat();
    }, 20000);
    return () => {
      isMountedRef.current = false;
      clearInterval(hbInterval);
      if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
      if (statusResetTimerRef.current) clearTimeout(statusResetTimerRef.current);
    };
  }, [setCounterName]);

  const handleSwitchMode = (mode) => {
    setCurrentMode(mode);
    setGlobalScannerMode(mode);
  };

  const handleLaserSubmit = (barcodeText) => {
    const evaluation = validateBarcode(barcodeText);
    if (!evaluation.isValid) {
      if (evaluation.cleanCode) {
        setErrorMessage(evaluation.errorReason === 'GS1_CHECKSUM_FAILED' 
          ? 'Invalid Checksum on Barcode' 
          : 'Invalid or Noisy Barcode');
        setScanStatus('error');
        playScanError();
        try { Vibration.vibrate([0, 50, 40, 50]); } catch (_) {}
      }
      return;
    }
    setLaserInput('');
    dispatchScan(evaluation.cleanCode);
  };

  // Safe camera facing toggle: turn off torch if switching to front camera
  const handleToggleFacing = () => {
    setFacing((prev) => {
      const next = prev === 'back' ? 'front' : 'back';
      if (next === 'front') {
        setTorch(false);
      }
      return next;
    });
  };

  // Permission button action
  const handlePermissionPress = async () => {
    if (permission?.canAskAgain) {
      await requestPermission();
    } else {
      await Linking.openSettings();
    }
  };

  const handleRetryCamera = useCallback(() => {
    autoRetriedSessionRef.current = false;
    isArmedRef.current = false;
    setIsArmed(false);
    isSendingScanRef.current = false;
    inFlightScansRef.current.clear();
    scanQueueRef.current = [];
    if (stabilizerRef.current) {
      stabilizerRef.current.reset();
      stabilizerRef.current.clearCooldown();
    }
    setCameraError(null);
    setCameraStalled(false);
    setIsScreenReady(false);
    setIsCameraReady(false);
    setTimeout(() => {
      setCameraSessionKey((k) => k + 1);
      setIsScreenReady(true);
    }, 200);
  }, []);

  // Dispatch scans in order so rapid hardware reads are queued rather than dropped.
  const dispatchScan = useCallback((barcodeToDispatch) => {
    const cleanData = typeof barcodeToDispatch === 'string' ? barcodeToDispatch.trim() : '';
    if (!cleanData) return;

    // 0. Smart Pairing QR detection (EXIDASH_PAIR): auto-lock URL + Store + Terminal + Session + Counter
    if (cleanData.startsWith('{') && cleanData.includes('"EXIDASH_PAIR"')) {
      try {
        const pairData = JSON.parse(cleanData);
        if (pairData?.type === 'EXIDASH_PAIR' && pairData.otp) {
          isArmedRef.current = false;
          setIsArmed(false);
          if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);

          const executePairing = async () => {
            setScanStatus('pending');
            setLastScanned(`Pairing ${pairData.counter || 'Counter'}…`);
            try {
              if (pairData.url) {
                await updateApiUrl(pairData.url);
              }
              const res = await storeApi.post('/auth/store-app/pair-device/', {
                otp: String(pairData.otp),
                device_id: useAuthStore.getState().deviceId || '',
                device_name: `${Platform.OS === 'ios' ? 'iPhone' : 'Android'} Store App`,
              });
              const d = res?.data || {};
              const lockedCtr = d.counter_name || pairData.counter || 'Counter 1';
              await setCounterName(lockedCtr);
              if (Array.isArray(d.store?.counters) && d.store.counters.length > 0) {
                await setCounters(d.store.counters);
              }
              await useAuthStore.getState().setPairedMeta(d.store || null, d.device_id || '', {
                terminal_id: d.terminal_id || pairData.terminal_id || 'POS-001',
                session_id: d.session_id || pairData.session_id || '',
                cashier_name: d.cashier_name || pairData.cashier_name || '',
                counter_name: lockedCtr,
              });
              setScannedCount(0);
              playScanBeep();
              setScanStatus('success');
              setLastScanned(`Paired: ${lockedCtr} (${d.terminal_id || pairData.terminal_id || 'POS-001'})`);
              setErrorMessage('');
              useToastStore.getState().showToast(`Phone paired with ${lockedCtr}`, 'success');
            } catch (e) {
              playScanError();
              const msg = e.response?.data?.error || 'Pairing QR invalid or expired.';
              setScanStatus('error');
              setErrorMessage(msg);
              useToastStore.getState().showToast(msg, 'error');
            }
          };

          // Wrong-counter safety confirmation if already paired to a different counter / terminal
          const curSess = useAuthStore.getState().pairingSession;
          const targetCtr = String(pairData.counter || 'Counter 1').trim();
          const targetTid = String(pairData.terminal_id || '').trim().toUpperCase();
          const alreadyOther = Boolean(
            useAuthStore.getState().deviceId &&
            (
              (targetTid && curSess?.terminal_id && targetTid !== String(curSess.terminal_id).toUpperCase()) ||
              (targetCtr.toLowerCase() !== String(counterNameRef.current || '').trim().toLowerCase())
            )
          );
          if (alreadyOther) {
            Alert.alert(
              'Switch POS Counter?',
              `This phone is currently paired to ${counterNameRef.current}${curSess?.terminal_id ? ` (${curSess.terminal_id})` : ''}.\n\nMove this scanner to ${targetCtr}${targetTid ? ` (${targetTid})` : ''}?`,
              [
                { text: 'Keep Current', style: 'cancel' },
                { text: 'Switch Counter', onPress: executePairing },
              ]
            );
          } else {
            executePairing();
          }
          return;
        }
      } catch (_) {}
    }

    // Deduplicate in-flight and already queued requests to prevent queue floods
    if (inFlightScansRef.current.has(cleanData) || scanQueueRef.current.includes(cleanData)) {
      return;
    }

    latestDetectedBarcodeRef.current = '';

    // Disarm trigger mode immediately upon capture and record dispatch for AUTO cooldown
    isArmedRef.current = false;
    setIsArmed(false);
    if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
    if (stabilizerRef.current) stabilizerRef.current.markDispatched(cleanData);

    // Bound queue length to max 3 items and delete dropped barcode from inFlightScansRef so it is never locked forever
    if (scanQueueRef.current.length >= 3) {
      const dropped = scanQueueRef.current.shift();
      if (dropped) inFlightScansRef.current.delete(dropped);
    }
    scanQueueRef.current.push(cleanData);
    inFlightScansRef.current.add(cleanData);

    playScanBeep();

    const processNextScan = () => {
      if (isSendingScanRef.current || !scanQueueRef.current.length) return;
      const nextBarcode = scanQueueRef.current.shift();
      isSendingScanRef.current = true;

      if (isMountedRef.current) {
        setLastScanned(nextBarcode);
        setScanStatus('pending');
        setErrorMessage('');
      }

      const userStore = getActiveStoreId();
      const devId = useAuthStore.getState().deviceId || '';
      const curSess = useAuthStore.getState().pairingSession || {};
      // Ultra-lightweight barcode-only dispatch (PC POS resolves product from O(1) RAM index!)
      storeApi.post('/orders/pos_remote_scan/', {
        barcode: nextBarcode,
        store_id: userStore,
        counter_name: counterNameRef.current,
        terminal_id: curSess.terminal_id || '',
        session_id: curSess.session_id || '',
        device_id: devId,
        light: true,
      }, { timeout: 3500 })
        .then((res) => {
          if (!isMountedRef.current) return;
          setIsServerOnline(true);
          useServerStatusStore.getState().setServerOnline();
          const assigned = res?.data?.assigned_counter;
          if (assigned && assigned !== counterNameRef.current) {
            setCounterName(assigned);
          }
          setScannedCount((n) => n + 1);
          setScanStatus('success');
          setErrorMessage('');
        })
        .catch((err) => {
          if (!isMountedRef.current) return;
          playScanError();
          if (err.response?.status === 403 && err.response?.data?.revoked) {
            useAuthStore.getState().clearPairing();
            setErrorMessage('Unpaired by Admin — scan Pairing QR on PC.');
            setScanStatus('error');
            return;
          }
          const serverError = err.response?.data?.error || err.response?.data?.detail;
          if (!err.response) {
            setIsServerOnline(false);
            setErrorMessage('Network timeout. Retrying scan...');
          } else {
            setErrorMessage(serverError || 'Barcode Rejected by POS');
          }
          setScanStatus('error');
        })
        .finally(() => {
          inFlightScansRef.current.delete(nextBarcode);
          isSendingScanRef.current = false;
          if (scanQueueRef.current.length) {
            processNextScan();
          } else {
            if (statusResetTimerRef.current) clearTimeout(statusResetTimerRef.current);
            statusResetTimerRef.current = setTimeout(() => {
              if (isMountedRef.current) {
                setScanStatus((prev) => (prev === 'success' ? null : prev));
              }
            }, 1800);
          }
        });
    };

    processNextScan();
  }, []);

  // Continuous Camera barcode detector with Layer 1-4 validation & stabilization
  // Guaranteed stable callback reference: prevents native CameraX analyzer detach/re-attach hangs
  const handleBarCodeScanned = useCallback((result) => {
    const isTrigger = scanMethodRef.current !== 'AUTO';
    // In Trigger/Button mode, never suppress preview frames via AUTO duplicate cooldown
    const stabilized = stabilizerRef.current
      ? stabilizerRef.current.feed(result, {
          bypassCooldown: isTrigger,
          recordDispatch: !isTrigger,
        })
      : null;
    if (!stabilized || !stabilized.code) return;

    const validatedCode = stabilized.code;
    const now = Date.now();
    latestDetectedBarcodeRef.current = validatedCode;
    latestDetectedTimeRef.current = now;

    if (!isTrigger) {
      // In AUTO mode: commit immediately when stabilized barcode passes consensus
      dispatchScan(validatedCode);
    } else if (isArmedRef.current) {
      // In TRIGGER / Button mode: if cashier tapped trigger button (isArmed is true), fire immediately
      dispatchScan(validatedCode);
    }
  }, [dispatchScan]);

  // Screen Tap or Shutter Button Handler (for BUTTON mode)
  const handleTriggerPress = useCallback(() => {
    const now = Date.now();
    const candidate = latestDetectedBarcodeRef.current;
    const candidateAge = now - latestDetectedTimeRef.current;

    try { Vibration.vibrate(30); } catch (_) {}

    // If a barcode was detected in view within the last 1500ms, fire immediately!
    if (candidate && candidateAge < 1500) {
      dispatchScan(candidate);
    } else {
      // Clear cooldown and arm the scanner: for the next 3.5 seconds, any barcode in frame fires once!
      if (stabilizerRef.current) stabilizerRef.current.clearCooldown();
      isArmedRef.current = true;
      setIsArmed(true);
      if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
      armedTimeoutRef.current = setTimeout(() => {
        isArmedRef.current = false;
        setIsArmed(false);
      }, 3500);
    }
  }, [dispatchScan]);

  // Toggle between AUTO and TRIGGER (Button) mode
  const handleToggleScanMethod = () => {
    const nextMethod = scanMethod === 'AUTO' ? 'TRIGGER' : 'AUTO';
    setScanMethod(nextMethod);
    setGlobalScanMethod(nextMethod);
    isArmedRef.current = false;
    setIsArmed(false);
    try { Vibration.vibrate(25); } catch (_) {}
  };

  // If in Hardware Laser Mode, render dedicated Zebra/Sunmi hardware scanner screen
  if (currentMode === 'LASER') {
    return (
      <SafeAreaView style={styles.laserContainer}>
        <StatusBar barStyle="light-content" backgroundColor="#0A0F1D" />
        
        {/* Top Header */}
        <View style={styles.laserHeader}>
          <TouchableOpacity
            onPress={() => {
              if (navigation.canGoBack()) navigation.goBack();
              else navigation.navigate('Home');
            }}
            style={styles.iconButton}
            activeOpacity={0.7}
          >
            <ArrowLeft size={22} color="#FFF" />
          </TouchableOpacity>

          <View style={styles.titleBadge}>
            <View style={[styles.liveDot, !isServerOnline && styles.liveDotOffline]} />
            <Text style={styles.titleText}>
              {isServerOnline ? 'POS LASER SCANNER' : 'POS (OFFLINE)'}
            </Text>
          </View>

          <TouchableOpacity
            onPress={() => handleSwitchMode('CAMERA')}
            style={styles.modeToggleBtn}
            activeOpacity={0.7}
          >
            <Camera size={16} color="#00E676" style={{ marginRight: 5 }} />
            <Text style={styles.modeToggleText}>Camera</Text>
          </TouchableOpacity>
        </View>

        {/* Paired POS Counter Selector (dynamic from Store Settings) */}
        <View style={{ flexDirection: 'row', justifyContent: 'center', flexWrap: 'wrap', gap: 8, paddingHorizontal: 14, paddingBottom: 10 }}>
          {!isPaired ? (
            <TouchableOpacity
              onPress={() => handleSwitchMode('CAMERA')}
              style={{ paddingHorizontal: 12, paddingVertical: 5, borderRadius: 12, backgroundColor: '#451A03', borderWidth: 1, borderColor: '#F59E0B' }}
            >
              <Text style={{ fontSize: 11, fontWeight: '700', color: '#FDE68A' }}>
                Not Paired — Switch to Camera to Scan Pairing QR
              </Text>
            </TouchableOpacity>
          ) : canSwitchCounter && COUNTER_CHOICES.length > 1 ? COUNTER_CHOICES.map((cname) => {
            const active = counterName === cname;
            return (
              <TouchableOpacity
                key={cname}
                onPress={() => setCounterName(cname)}
                activeOpacity={0.8}
                style={{
                  paddingHorizontal: 10,
                  paddingVertical: 5,
                  borderRadius: 12,
                  backgroundColor: active ? '#064E3B' : '#1F2937',
                  borderWidth: 1,
                  borderColor: active ? '#10B981' : '#374151',
                }}
              >
                <Text style={{ fontSize: 11, fontWeight: '700', color: active ? '#A7F3D0' : '#9CA3AF' }}>
                  {cname}
                </Text>
              </TouchableOpacity>
            );
          }) : (
            <View style={{ paddingHorizontal: 12, paddingVertical: 5, borderRadius: 12, backgroundColor: '#064E3B', borderWidth: 1, borderColor: '#10B981' }}>
              <Text style={{ fontSize: 11, fontWeight: '700', color: '#A7F3D0' }}>
                Locked to {counterName}
              </Text>
            </View>
          )}
        </View>

        {/* Center Scanner Body */}
        <View style={styles.laserBody}>
          <View style={styles.laserIconCircle}>
            <ScanBarcode size={64} color="#00E676" />
          </View>

          <Text style={styles.laserTitle}>Hardware Laser Mode Active</Text>
          <Text style={styles.laserDesc}>
            Pull the hardware trigger on your physical scanner to beam barcodes straight into the POS counter PC.
          </Text>

          {/* Rapid laser hardware input field */}
          <View style={styles.laserInputWrapper}>
            <TextInput
              ref={laserInputRef}
              autoFocus={true}
              blurOnSubmit={false}
              showSoftInputOnFocus={false}
              value={laserInput}
              onChangeText={setLaserInput}
              onSubmitEditing={(e) => handleLaserSubmit(e.nativeEvent.text)}
              placeholder="Aim laser and pull trigger..."
              placeholderTextColor="#555"
              style={styles.laserTextInput}
            />
          </View>

          {/* Feedback status pill */}
          {lastScanned ? (
            <View style={[styles.laserFeedbackCard, scanStatus === 'error' ? styles.laserCardError : styles.laserCardSuccess]}>
              <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, marginBottom: 4 }}>
                {scanStatus === 'error' ? (
                  <AlertCircle size={18} color="#FF5252" />
                ) : scanStatus === 'pending' ? (
                  <ActivityIndicator size="small" color="#00E676" />
                ) : (
                  <CheckCircle2 size={18} color="#00E676" />
                )}
                <Text style={{ color: scanStatus === 'error' ? '#FF5252' : '#00E676', fontWeight: 'bold' }}>
                  {scanStatus === 'error' ? (errorMessage || 'Scan Rejected') : scanStatus === 'pending' ? 'Sending to POS Billing PC...' : 'Sent to POS Billing PC'}
                </Text>
              </View>
              <Text style={styles.laserBarcodeText}>{lastScanned}</Text>
            </View>
          ) : (
            <View style={styles.laserWaitingCard}>
              <Text style={{ color: '#666', fontSize: 13, fontWeight: '600' }}>
                Waiting for laser trigger...
              </Text>
            </View>
          )}
        </View>
      </SafeAreaView>
    );
  }

  // Camera Mode Permissions
  if (!permission) {
    return (
      <View style={styles.centerContainer}>
        <ActivityIndicator color="#00E676" size="large" />
        <Text style={styles.initializingText}>Checking camera access...</Text>
      </View>
    );
  }

  if (!permission.granted) {
    return (
      <SafeAreaView style={styles.permContainer}>
        <AlertTriangle size={64} color="#FF3D00" style={{ marginBottom: 16 }} />
        <Text style={styles.permTitle}>Camera Access Required</Text>
        <Text style={styles.permDesc}>
          Camera permission is required to scan barcodes using your phone camera.
        </Text>
        <TouchableOpacity onPress={handlePermissionPress} style={styles.permBtn}>
          <Text style={styles.permBtnText}>
            {permission.canAskAgain ? 'Grant Camera Permission' : 'Open Device Settings'}
          </Text>
        </TouchableOpacity>
        <TouchableOpacity onPress={() => handleSwitchMode('LASER')} style={{ marginTop: 20, padding: 8 }}>
          <Text style={{ color: '#00E676', fontWeight: 'bold' }}>Use Hardware Laser Scanner Mode Instead</Text>
        </TouchableOpacity>
      </SafeAreaView>
    );
  }

  return (
    <View style={styles.container}>
      <StatusBar barStyle="light-content" translucent backgroundColor="transparent" />

      {/* 100% Full-Screen Edge-to-Edge Camera Preview */}
      <View style={styles.cameraWrapper}>
        {canMountCamera && (
          <CameraView
            key={cameraSessionKey}
            style={styles.camera}
            facing={facing}
            zoom={zoom}
            enableTorch={torch && facing === 'back'}
            onCameraReady={() => {
              setIsCameraReady(true);
              setCameraStalled(false);
            }}
            onMountError={(err) => {
              console.warn('PosScanner CameraView mount error:', err);
              setCameraError(err?.message || 'Failed to start camera hardware preview.');
            }}
            onBarcodeScanned={handleBarCodeScanned}
            barcodeScannerSettings={BARCODE_SETTINGS}
          />
        )}

        {/* Loading overlay while camera initializes (or recovery button if CameraX stalled) */}
        {(!isScreenReady || !isCameraReady) && !cameraError && (
          <View style={styles.loadingOverlay} pointerEvents={cameraStalled ? 'auto' : 'none'}>
            <ActivityIndicator size="large" color="#00E676" />
            <Text style={styles.loadingText}>
              {cameraStalled ? 'Camera preview paused or blocked' : 'Initializing camera...'}
            </Text>
            {cameraStalled && (
              <TouchableOpacity onPress={handleRetryCamera} style={[styles.retryBtn, { marginTop: 12 }]} activeOpacity={0.8}>
                <RefreshCw size={18} color="#000" style={{ marginRight: 8 }} />
                <Text style={styles.retryBtnText}>Restart Camera</Text>
              </TouchableOpacity>
            )}
          </View>
        )}

        {/* Hardware mount error recovery screen */}
        {cameraError && (
          <View style={styles.errorOverlay}>
            <AlertTriangle color="#FF3D00" size={54} style={{ marginBottom: 16 }} />
            <Text style={styles.errorTitle}>Camera Error</Text>
            <Text style={styles.errorDesc}>{cameraError}</Text>
            <TouchableOpacity onPress={handleRetryCamera} style={styles.retryBtn} activeOpacity={0.8}>
              <RefreshCw size={18} color="#000" style={{ marginRight: 8 }} />
              <Text style={styles.retryBtnText}>Retry Camera</Text>
            </TouchableOpacity>
            <TouchableOpacity onPress={() => handleSwitchMode('LASER')} style={{ marginTop: 16, padding: 8 }}>
              <Text style={{ color: '#00E676', fontWeight: 'bold' }}>Switch to Laser Scanner Mode</Text>
            </TouchableOpacity>
          </View>
        )}

        {/* Screen Tap trigger for BUTTON mode (Invisible full-screen touch target) */}
        {scanMethod === 'TRIGGER' && isCameraReady && !cameraError && (
          <TouchableOpacity
            style={StyleSheet.absoluteFillObject}
            activeOpacity={1}
            onPress={handleTriggerPress}
          />
        )}

        {/* TOP FLOATING CONTROLS OVERLAY */}
        <SafeAreaView edges={['top']} pointerEvents="box-none" style={styles.topSafeArea}>
          <View pointerEvents="box-none" style={styles.topBar}>
            {/* Back Button */}
            <TouchableOpacity
              onPress={() => {
                if (navigation.canGoBack()) navigation.goBack();
                else navigation.navigate('Home');
              }}
              style={styles.glassIconButton}
              activeOpacity={0.7}
            >
              <ArrowLeft size={22} color="#FFF" />
            </TouchableOpacity>

            {/* Mode Switcher: Trigger Mode vs Auto Scan */}
            <TouchableOpacity
              onPress={handleToggleScanMethod}
              style={[
                styles.methodToggleBtn,
                scanMethod === 'AUTO' ? styles.methodToggleBtnAuto : styles.methodToggleBtnTrigger
              ]}
              activeOpacity={0.7}
            >
              {scanMethod === 'AUTO' ? (
                <>
                  <Sparkles size={14} color="#00E676" style={{ marginRight: 5 }} />
                  <Text style={styles.methodToggleTextAuto}>Auto Scan</Text>
                </>
              ) : (
                <>
                  <ScanBarcode size={14} color="#60A5FA" style={{ marginRight: 5 }} />
                  <Text style={styles.methodToggleTextTrigger}>Button Mode</Text>
                </>
              )}
            </TouchableOpacity>

            {/* Right Action Icons (Restart, Laser, Torch, Camera Switch) */}
            <View style={styles.topRightActions}>
              <TouchableOpacity
                onPress={handleRetryCamera}
                style={styles.glassIconButton}
                activeOpacity={0.7}
              >
                <RefreshCw size={18} color="#FFF" />
              </TouchableOpacity>

              <TouchableOpacity
                onPress={() => handleSwitchMode('LASER')}
                style={styles.modeToggleBtn}
                activeOpacity={0.7}
              >
                <ScanBarcode size={15} color="#00E676" style={{ marginRight: 4 }} />
                <Text style={styles.modeToggleText}>Laser</Text>
              </TouchableOpacity>

              <TouchableOpacity
                onPress={() => setTorch((prev) => !prev)}
                disabled={facing === 'front'}
                style={[
                  styles.glassIconButton, 
                  torch && facing === 'back' && styles.glassIconButtonActive,
                  facing === 'front' && { opacity: 0.35 }
                ]}
                activeOpacity={0.7}
              >
                {torch && facing === 'back' ? (
                  <Zap size={20} color="#FFD700" />
                ) : (
                  <ZapOff size={20} color="#FFF" />
                )}
              </TouchableOpacity>

              <TouchableOpacity
                onPress={handleToggleFacing}
                style={styles.glassIconButton}
                activeOpacity={0.7}
              >
                <SwitchCamera size={20} color="#FFF" />
              </TouchableOpacity>
            </View>
          </View>
          <View pointerEvents="box-none" style={{ flexDirection: 'row', justifyContent: 'center', flexWrap: 'wrap', gap: 6, marginTop: 8, paddingHorizontal: 12 }}>
            {!isPaired ? (
              <View style={{ paddingHorizontal: 12, paddingVertical: 5, borderRadius: 12, backgroundColor: 'rgba(120, 53, 15, 0.92)', borderWidth: 1, borderColor: '#F59E0B' }}>
                <Text style={{ fontSize: 11, fontWeight: '800', color: '#FDE68A' }}>
                  {isPairMode ? 'Aim at Desktop Pairing QR to Lock Counter' : 'Not Paired — Scan Pairing QR from PC'}
                </Text>
              </View>
            ) : canSwitchCounter && COUNTER_CHOICES.length > 1 ? COUNTER_CHOICES.map((cname) => {
              const active = counterName === cname;
              return (
                <TouchableOpacity
                  key={cname}
                  onPress={() => setCounterName(cname)}
                  activeOpacity={0.8}
                  style={{
                    paddingHorizontal: 10,
                    paddingVertical: 4,
                    borderRadius: 12,
                    backgroundColor: active ? 'rgba(6, 78, 59, 0.92)' : 'rgba(17, 24, 39, 0.78)',
                    borderWidth: 1,
                    borderColor: active ? '#10B981' : 'rgba(255,255,255,0.22)',
                  }}
                >
                  <Text style={{ fontSize: 10.5, fontWeight: '700', color: active ? '#A7F3D0' : '#E5E7EB' }}>
                    {cname}
                  </Text>
                </TouchableOpacity>
              );
            }) : (
              <View style={{ paddingHorizontal: 12, paddingVertical: 4, borderRadius: 12, backgroundColor: 'rgba(6, 78, 59, 0.92)', borderWidth: 1, borderColor: '#10B981' }}>
                <Text style={{ fontSize: 10.5, fontWeight: '700', color: '#A7F3D0' }}>
                  Locked to {counterName}
                </Text>
              </View>
            )}
          </View>
        </SafeAreaView>

        {/* BOTTOM FLOATING CONTROLS OVERLAY */}
        <SafeAreaView edges={['bottom']} pointerEvents="box-none" style={styles.bottomSafeArea}>
          <View pointerEvents="box-none" style={styles.bottomContainer}>
            {/* Live HUD Pill (Terminal ID · Cashier · Scanned Count) */}
            {isPaired && (
              <View style={{ backgroundColor: 'rgba(15, 23, 42, 0.85)', borderWidth: 1, borderColor: 'rgba(74,222,128,0.45)', borderRadius: 16, paddingHorizontal: 14, paddingVertical: 6, flexDirection: 'row', alignItems: 'center', gap: 10 }}>
                <View style={{ width: 8, height: 8, borderRadius: 4, backgroundColor: isServerOnline ? '#4ADE80' : '#F59E0B' }} />
                <Text style={{ color: '#F8FAFC', fontSize: 11.5, fontWeight: '700' }}>
                  {counterName}
                  {pairingSession?.terminal_id ? ` · ${pairingSession.terminal_id}` : ''}
                  {pairingSession?.cashier_name ? ` · ${pairingSession.cashier_name}` : ''}
                </Text>
                <View style={{ backgroundColor: 'rgba(74,222,128,0.18)', borderRadius: 8, paddingHorizontal: 7, paddingVertical: 2 }}>
                  <Text style={{ color: '#86EFAC', fontSize: 10.5, fontWeight: '800' }}>
                    {scannedCount} scanned
                  </Text>
                </View>
              </View>
            )}

            {/* Native Zoom Controls Bar */}
            <View style={styles.zoomContainer}>
              <CameraZoomBar zoom={zoom} onZoomChange={setZoom} />
            </View>

            {/* BUTTON MODE: Floating Scan/Shutter Button */}
            {scanMethod === 'TRIGGER' && isCameraReady && !cameraError && (
              <TouchableOpacity
                onPress={handleTriggerPress}
                activeOpacity={0.75}
                style={[
                  styles.triggerBtn,
                  isArmed && styles.triggerBtnArmed
                ]}
              >
                <View style={styles.triggerBtnInner}>
                  <ScanBarcode 
                    size={30} 
                    color={isArmed ? "#000" : "#00E676"} 
                  />
                  <Text style={[
                    styles.triggerBtnText,
                    isArmed && styles.triggerBtnTextActive
                  ]}>
                    {isArmed ? "AIMING..." : "SCAN NOW"}
                  </Text>
                </View>
              </TouchableOpacity>
            )}

            {/* Status Feedback Toast Pill */}
            <View pointerEvents="box-none" style={styles.statusContainer}>
              {scanStatus === 'success' && (
                <View style={[styles.statusPill, styles.statusSuccess]}>
                  <CheckCircle2 size={18} color="#00E676" style={{ marginRight: 6 }} />
                  <Text style={styles.statusText} numberOfLines={1}>
                    Sent: {lastScanned}
                  </Text>
                </View>
              )}

              {scanStatus === 'pending' && (
                <View style={[styles.statusPill, styles.statusSuccess]}>
                  <ActivityIndicator size="small" color="#00E676" style={{ marginRight: 6 }} />
                  <Text style={styles.statusText} numberOfLines={1}>
                    Sending: {lastScanned}
                  </Text>
                </View>
              )}

              {scanStatus === 'error' && (
                <View style={[styles.statusPill, styles.statusError]}>
                  <AlertCircle size={18} color="#FF5252" style={{ marginRight: 6 }} />
                  <Text style={styles.statusText} numberOfLines={1}>
                    {errorMessage || 'Failed to send barcode'}
                  </Text>
                </View>
              )}

              {!scanStatus && (
                <View style={styles.hintPill}>
                  <Text style={styles.hintText}>
                    {scanMethod === 'TRIGGER' 
                      ? 'Tap screen or press SCAN NOW to capture' 
                      : 'Auto mode: point camera at barcode'}
                  </Text>
                </View>
              )}
            </View>
          </View>
        </SafeAreaView>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#000',
    width: '100%',
    height: '100%',
  },
  cameraWrapper: {
    flex: 1,
    position: 'relative',
    backgroundColor: '#000',
    overflow: 'hidden',
    width: '100%',
    height: '100%',
  },
  camera: {
    ...StyleSheet.absoluteFillObject,
    width: '100%',
    height: '100%',
  },
  centerContainer: {
    flex: 1,
    backgroundColor: '#000',
    justifyContent: 'center',
    alignItems: 'center',
    gap: 12,
  },
  initializingText: {
    color: '#9CA3AF',
    fontSize: 14,
    fontWeight: '500',
  },
  loadingOverlay: {
    ...StyleSheet.absoluteFillObject,
    justifyContent: 'center',
    alignItems: 'center',
    backgroundColor: '#000',
    zIndex: 10,
    gap: 12,
  },
  loadingText: {
    color: '#9CA3AF',
    fontSize: 13,
    fontWeight: '500',
  },
  errorOverlay: {
    ...StyleSheet.absoluteFillObject,
    justifyContent: 'center',
    alignItems: 'center',
    backgroundColor: '#0A0E1A',
    paddingHorizontal: 28,
    zIndex: 20,
  },
  errorTitle: {
    color: '#FFF',
    fontSize: 20,
    fontWeight: '700',
    marginBottom: 8,
    textAlign: 'center',
  },
  errorDesc: {
    color: '#9CA3AF',
    fontSize: 14,
    textAlign: 'center',
    lineHeight: 20,
    marginBottom: 24,
  },
  retryBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#00E676',
    paddingVertical: 14,
    paddingHorizontal: 28,
    borderRadius: 12,
    width: '80%',
    maxWidth: 260,
  },
  retryBtnText: {
    color: '#000',
    fontSize: 15,
    fontWeight: '700',
  },
  permContainer: {
    flex: 1,
    backgroundColor: '#000',
    justifyContent: 'center',
    alignItems: 'center',
    padding: 24,
  },
  permTitle: {
    color: '#FFF',
    fontSize: 20,
    fontWeight: 'bold',
    marginBottom: 8,
  },
  permDesc: {
    color: '#9CA3AF',
    textAlign: 'center',
    marginBottom: 24,
    lineHeight: 20,
  },
  permBtn: {
    backgroundColor: '#00E676',
    paddingVertical: 13,
    paddingHorizontal: 32,
    borderRadius: 12,
  },
  permBtnText: {
    color: '#000',
    fontWeight: 'bold',
    fontSize: 15,
  },
  topSafeArea: {
    position: 'absolute',
    top: 0,
    left: 0,
    right: 0,
    zIndex: 50,
  },
  topBar: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 16,
    paddingVertical: 10,
  },
  glassIconButton: {
    width: 44,
    height: 44,
    borderRadius: 22,
    backgroundColor: 'rgba(20, 20, 20, 0.65)',
    borderWidth: 1,
    borderColor: 'rgba(255, 255, 255, 0.15)',
    justifyContent: 'center',
    alignItems: 'center',
  },
  glassIconButtonActive: {
    backgroundColor: 'rgba(255, 215, 0, 0.22)',
    borderColor: '#FFD700',
  },
  titleBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: 'rgba(0, 0, 0, 0.6)',
    paddingHorizontal: 14,
    paddingVertical: 7,
    borderRadius: 20,
    borderWidth: 1,
    borderColor: 'rgba(255, 255, 255, 0.12)',
    gap: 7,
  },
  liveDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
    backgroundColor: '#00E676',
  },
  liveDotOffline: {
    backgroundColor: '#F59E0B',
  },
  titleText: {
    color: '#FFF',
    fontSize: 12,
    fontWeight: '700',
    letterSpacing: 0.5,
  },
  topRightActions: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  modeToggleBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: 'rgba(0, 230, 118, 0.15)',
    borderWidth: 1,
    borderColor: '#00E676',
    paddingHorizontal: 10,
    paddingVertical: 7,
    borderRadius: 20,
  },
  modeToggleText: {
    color: '#00E676',
    fontSize: 12,
    fontWeight: '700',
  },
  methodToggleBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: 20,
    borderWidth: 1,
    backgroundColor: 'rgba(20, 20, 20, 0.75)',
  },
  methodToggleBtnTrigger: {
    borderColor: '#60A5FA',
    backgroundColor: 'rgba(96, 165, 250, 0.12)',
  },
  methodToggleBtnAuto: {
    borderColor: '#00E676',
    backgroundColor: 'rgba(0, 230, 118, 0.12)',
  },
  methodToggleTextAuto: {
    color: '#00E676',
    fontSize: 12,
    fontWeight: '700',
    letterSpacing: 0.3,
  },
  methodToggleTextTrigger: {
    color: '#60A5FA',
    fontSize: 12,
    fontWeight: '700',
    letterSpacing: 0.3,
  },
  bottomSafeArea: {
    position: 'absolute',
    bottom: 0,
    left: 0,
    right: 0,
    zIndex: 50,
  },
  bottomContainer: {
    paddingBottom: 20,
    paddingHorizontal: 16,
    alignItems: 'center',
    gap: 12,
  },
  zoomContainer: {
    alignItems: 'center',
  },
  triggerBtn: {
    width: 170,
    height: 52,
    borderRadius: 26,
    backgroundColor: 'rgba(0, 230, 118, 0.15)',
    borderWidth: 2,
    borderColor: '#00E676',
    justifyContent: 'center',
    alignItems: 'center',
    shadowColor: '#00E676',
    shadowOffset: { width: 0, height: 4 },
    shadowOpacity: 0.35,
    shadowRadius: 8,
    elevation: 6,
  },
  triggerBtnArmed: {
    backgroundColor: '#00E676',
    borderColor: '#FFF',
  },
  triggerBtnInner: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  triggerBtnText: {
    color: '#00E676',
    fontSize: 14,
    fontWeight: '800',
    letterSpacing: 0.8,
  },
  triggerBtnTextActive: {
    color: '#000',
  },
  statusContainer: {
    minHeight: 44,
    justifyContent: 'center',
    alignItems: 'center',
    width: '100%',
  },
  statusPill: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 18,
    paddingVertical: 10,
    borderRadius: 25,
    maxWidth: '90%',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 4 },
    shadowOpacity: 0.5,
    shadowRadius: 6,
    elevation: 6,
  },
  statusSuccess: {
    backgroundColor: 'rgba(15, 30, 20, 0.92)',
    borderWidth: 1.5,
    borderColor: '#00E676',
  },
  statusError: {
    backgroundColor: 'rgba(40, 15, 15, 0.92)',
    borderWidth: 1.5,
    borderColor: '#FF5252',
  },
  statusText: {
    color: '#FFF',
    fontWeight: '700',
    fontSize: 14,
  },
  hintPill: {
    backgroundColor: 'rgba(0, 0, 0, 0.65)',
    paddingHorizontal: 14,
    paddingVertical: 6,
    borderRadius: 16,
    borderWidth: 1,
    borderColor: 'rgba(255, 255, 255, 0.12)',
  },
  hintText: {
    color: '#D1D5DB',
    fontSize: 12,
    fontWeight: '500',
  },
  laserContainer: {
    flex: 1,
    backgroundColor: '#0A0F1D',
  },
  laserHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#1F2937',
  },
  laserBody: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 24,
  },
  laserIconCircle: {
    width: 120,
    height: 120,
    borderRadius: 60,
    backgroundColor: 'rgba(0, 230, 118, 0.1)',
    borderWidth: 2,
    borderColor: '#00E676',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 24,
  },
  laserTitle: {
    color: '#FFF',
    fontSize: 22,
    fontWeight: 'bold',
    marginBottom: 8,
    textAlign: 'center',
  },
  laserDesc: {
    color: '#9CA3AF',
    fontSize: 14,
    textAlign: 'center',
    lineHeight: 22,
    marginBottom: 32,
    maxWidth: 320,
  },
  laserInputWrapper: {
    width: '100%',
    maxWidth: 320,
    marginBottom: 24,
  },
  laserTextInput: {
    backgroundColor: '#111827',
    borderWidth: 1.5,
    borderColor: '#00E676',
    borderRadius: 14,
    color: '#FFF',
    paddingHorizontal: 18,
    paddingVertical: 14,
    fontSize: 16,
    textAlign: 'center',
    fontWeight: '600',
  },
  laserFeedbackCard: {
    width: '100%',
    maxWidth: 320,
    padding: 16,
    borderRadius: 16,
    alignItems: 'center',
  },
  laserCardSuccess: {
    backgroundColor: 'rgba(15, 30, 20, 0.92)',
    borderWidth: 1.5,
    borderColor: '#00E676',
  },
  laserCardError: {
    backgroundColor: 'rgba(40, 15, 15, 0.92)',
    borderWidth: 1.5,
    borderColor: '#FF5252',
  },
  laserBarcodeText: {
    color: '#FFF',
    fontSize: 18,
    fontWeight: 'bold',
    fontFamily: 'monospace',
  },
  laserWaitingCard: {
    paddingHorizontal: 18,
    paddingVertical: 10,
    borderRadius: 20,
    backgroundColor: '#111827',
  },
  iconButton: {
    width: 40,
    height: 40,
    borderRadius: 20,
    backgroundColor: 'rgba(255, 255, 255, 0.1)',
    justifyContent: 'center',
    alignItems: 'center',
  },
});
