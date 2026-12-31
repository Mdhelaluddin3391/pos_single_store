import React, { useState, useEffect, useRef, useCallback } from 'react';
import { 
  View, 
  TextInput, 
  TouchableOpacity, 
  Text, 
  StyleSheet, 
  Modal, 
  ActivityIndicator, 
  StatusBar, 
  Linking,
  Vibration,
  AppState
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { CameraView, useCameraPermissions } from 'expo-camera';
import { 
  Camera, 
  X, 
  AlertTriangle, 
  Zap, 
  ZapOff, 
  SwitchCamera, 
  ScanBarcode, 
  CheckCircle2,
  Sparkles,
  RefreshCw
} from 'lucide-react-native';
import { useSettingsStore } from '../store/useSettingsStore';
import { usePosDisplayStore } from '../store/usePosDisplayStore';
import CameraZoomBar from './CameraZoomBar';
import { playScanBeep } from '../utils/soundService';
import { BarcodeStabilizer } from '../utils/barcodeValidator';

// Supported retail, warehouse, QR and packaging barcodes
const BARCODE_SETTINGS = {
  barcodeTypes: ['qr', 'ean13', 'ean8', 'upc_a', 'upc_e', 'code39', 'code93', 'code128', 'codabar', 'itf14'],
};

export default function UniversalScanner({ 
  value, 
  onChange, 
  onChangeText, 
  onSubmit, 
  placeholder, 
  icon: Icon, 
  autoFocus = false, 
  id, 
  showCamera = true, 
  title = "Scan Barcode",
  autoCapitalize = "none"
}) {
  const scannerMode = useSettingsStore(state => state.scannerMode);
  const globalScanMethod = useSettingsStore(state => state.scanMethod);
  const setGlobalScanMethod = useSettingsStore(state => state.setScanMethod);
  const isFlashlightEnabled = useSettingsStore(state => state.isFlashlightEnabled);
  const toggleFlashlight = useSettingsStore(state => state.toggleFlashlight);

  const [permission, requestPermission] = useCameraPermissions();
  const isQrModalVisible = usePosDisplayStore(state => state.isModalVisible);
  const [isCameraOpen, setIsCameraOpen] = useState(false);
  const [isModalReady, setIsModalReady] = useState(false);
  const [isCameraReady, setIsCameraReady] = useState(false);
  const [isAppActive, setIsAppActive] = useState(AppState.currentState === 'active');
  const [cameraSessionKey, setCameraSessionKey] = useState(0);
  const [cameraStalled, setCameraStalled] = useState(false);
  const [cameraError, setCameraError] = useState(null);
  const [facing, setFacing] = useState('back');
  const [zoom, setZoom] = useState(0);
  const [scanMethod, setScanMethod] = useState(globalScanMethod || 'TRIGGER'); // Default: 'TRIGGER' (Button Mode)
  const [isArmed, setIsArmed] = useState(false);
  const [scannedFeedback, setScannedFeedback] = useState('');

  // Dynamic callback refs to keep CameraView onBarcodeScanned 100% stable across renders
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;
  const onChangeTextRef = useRef(onChangeText);
  onChangeTextRef.current = onChangeText;
  const onSubmitRef = useRef(onSubmit);
  onSubmitRef.current = onSubmit;

  const scanMethodRef = useRef(scanMethod);
  scanMethodRef.current = scanMethod;
  const isArmedRef = useRef(isArmed);
  isArmedRef.current = isArmed;

  // Scan state refs kept outside React state to avoid re-renders on scanner events
  const isScanningLockedRef = useRef(false);
  const latestDetectedBarcodeRef = useRef('');
  const latestDetectedTimeRef = useRef(0);
  const armedTimeoutRef = useRef(null);
  const closeTimerRef = useRef(null);
  const submitTimerRef = useRef(null);
  const unlockTimerRef = useRef(null);
  const autoRetriedSessionRef = useRef(false);
  const stabilizerRef = useRef(null);
  if (!stabilizerRef.current) {
    stabilizerRef.current = new BarcodeStabilizer({
      minMatchesForNonGs1: 2,
      frameWindowMs: 700,
      duplicateCooldownMs: 800,
    });
  }

  // Always show camera button so users can easily scan anywhere in the app
  const shouldShowCamera = showCamera !== false;
  const canMountCamera = isCameraOpen && isModalReady && isAppActive && !isQrModalVisible && !cameraError;

  // Release CameraX cleanly when app goes background / screen locks, and remount on return
  useEffect(() => {
    const sub = AppState.addEventListener('change', (nextState) => {
      const active = nextState === 'active';
      setIsAppActive(active);
      if (!active) {
        setIsCameraReady(false);
        setCameraStalled(false);
      } else if (isCameraOpen) {
        isScanningLockedRef.current = false;
        setCameraError(null);
        setIsCameraReady(false);
        setCameraStalled(false);
        autoRetriedSessionRef.current = false;
        setCameraSessionKey((k) => k + 1);
      }
    });
    return () => sub.remove();
  }, [isCameraOpen]);

  // Safe Android surface settlement: ensures Modal window transition finishes before CameraX mounts
  useEffect(() => {
    let timer;
    if (isCameraOpen && isAppActive && !isQrModalVisible) {
      setIsCameraReady(false);
      setCameraStalled(false);
      timer = setTimeout(() => {
        setIsModalReady(true);
      }, 140);
    } else {
      setIsModalReady(false);
      setIsCameraReady(false);
      setCameraStalled(false);
      if (!isCameraOpen) setCameraError(null);
    }
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [isCameraOpen, isAppActive, isQrModalVisible]);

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

  // Sync scan method when global setting changes
  useEffect(() => {
    if (globalScanMethod) {
      setScanMethod(globalScanMethod);
    }
  }, [globalScanMethod]);

  // Request camera permission when modal opens if not yet granted
  useEffect(() => {
    if (isCameraOpen) {
      if (!permission) {
        requestPermission().catch((e) => console.warn('Camera permission request error:', e));
      } else if (!permission.granted && permission.canAskAgain) {
        requestPermission().catch((e) => console.warn('Camera permission request error:', e));
      }
    }
  }, [isCameraOpen, permission]);

  // Clean up all timers and locks on unmount or modal close
  useEffect(() => {
    if (!isCameraOpen) {
      isArmedRef.current = false;
      isScanningLockedRef.current = false;
      autoRetriedSessionRef.current = false;
      setIsArmed(false);
      setScannedFeedback('');
      if (stabilizerRef.current) stabilizerRef.current.reset();
      if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
      if (closeTimerRef.current) clearTimeout(closeTimerRef.current);
      if (submitTimerRef.current) clearTimeout(submitTimerRef.current);
      if (unlockTimerRef.current) clearTimeout(unlockTimerRef.current);
    }
  }, [isCameraOpen]);

  useEffect(() => {
    return () => {
      if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
      if (closeTimerRef.current) clearTimeout(closeTimerRef.current);
      if (submitTimerRef.current) clearTimeout(submitTimerRef.current);
      if (unlockTimerRef.current) clearTimeout(unlockTimerRef.current);
    };
  }, []);

  // Commit scanned barcode to parent & sound feedback (Guaranteed 100% stable callback)
  const dispatchBarcode = useCallback((cleanData) => {
    if (!cleanData || isScanningLockedRef.current) return;
    isScanningLockedRef.current = true;

    // Disarm trigger mode immediately upon capture
    isArmedRef.current = false;
    setIsArmed(false);
    if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
    if (stabilizerRef.current) stabilizerRef.current.markDispatched(cleanData);

    // Audio feedback (non-blocking)
    playScanBeep();

    setScannedFeedback(cleanData);

    // Notify parent handlers via stable refs
    if (typeof onChangeRef.current === 'function') {
      onChangeRef.current({ target: { value: cleanData } });
    }
    if (typeof onChangeTextRef.current === 'function') {
      onChangeTextRef.current(cleanData);
    }

    // Brief delay to let the user see feedback and hear beep
    if (closeTimerRef.current) clearTimeout(closeTimerRef.current);
    closeTimerRef.current = setTimeout(() => {
      setIsCameraOpen(false);
      setScannedFeedback('');
    }, 280);

    // Auto-submit if onSubmit handler is provided
    if (onSubmitRef.current) {
      if (submitTimerRef.current) clearTimeout(submitTimerRef.current);
      submitTimerRef.current = setTimeout(() => {
        if (typeof onSubmitRef.current === 'function') {
          onSubmitRef.current(cleanData);
        }
      }, 300);
    }

    // Release scan lock after delay
    if (unlockTimerRef.current) clearTimeout(unlockTimerRef.current);
    unlockTimerRef.current = setTimeout(() => {
      isScanningLockedRef.current = false;
    }, 600);
  }, []);

  // Barcode detection stream from CameraView with Layer 1-4 validation & stabilization
  // Guaranteed stable callback reference: prevents native CameraX analyzer detach/re-attach hangs
  const handleBarCodeScanned = useCallback((result) => {
    if (isScanningLockedRef.current) return;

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
      // In AUTO mode: commit immediately when validated barcode passes consensus
      dispatchBarcode(validatedCode);
    } else if (isArmedRef.current && !isScanningLockedRef.current) {
      // In TRIGGER / Button mode: if cashier tapped trigger button (armed), fire immediately
      dispatchBarcode(validatedCode);
    }
  }, [dispatchBarcode]);

  // Trigger button or screen tap action (for BUTTON mode)
  const handleTriggerPress = useCallback(() => {
    const now = Date.now();
    const candidate = latestDetectedBarcodeRef.current;
    const candidateAge = now - latestDetectedTimeRef.current;

    try { Vibration.vibrate(30); } catch (_) {}

    // If a barcode was detected in view within the last 1500ms, fire immediately!
    if (candidate && candidateAge < 1500 && !isScanningLockedRef.current) {
      dispatchBarcode(candidate);
    } else {
      // Clear any stale lock/cooldown and arm the scanner for 3.5 seconds
      isScanningLockedRef.current = false;
      if (stabilizerRef.current) stabilizerRef.current.clearCooldown();
      isArmedRef.current = true;
      setIsArmed(true);
      if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
      armedTimeoutRef.current = setTimeout(() => {
        isArmedRef.current = false;
        setIsArmed(false);
      }, 3500);
    }
  }, [dispatchBarcode]);

  // Toggle between AUTO and TRIGGER (Button) mode
  const handleToggleScanMethod = () => {
    const nextMethod = scanMethod === 'AUTO' ? 'TRIGGER' : 'AUTO';
    setScanMethod(nextMethod);
    setGlobalScanMethod(nextMethod);
    isArmedRef.current = false;
    setIsArmed(false);
    if (armedTimeoutRef.current) clearTimeout(armedTimeoutRef.current);
    if (stabilizerRef.current) stabilizerRef.current.clearCooldown();
    try { Vibration.vibrate(25); } catch (_) {}
  };

  // Safe camera facing toggle (Back / Front)
  const handleToggleFacing = () => {
    setFacing((prev) => (prev === 'back' ? 'front' : 'back'));
  };

  // Open camera modal with clean initial state
  const openCamera = async () => {
    isScanningLockedRef.current = false;
    latestDetectedBarcodeRef.current = '';
    latestDetectedTimeRef.current = 0;
    autoRetriedSessionRef.current = false;
    if (stabilizerRef.current) {
      stabilizerRef.current.reset();
      stabilizerRef.current.clearCooldown();
    }
    setZoom(0);
    setIsArmed(false);
    setScannedFeedback('');
    setCameraError(null);
    setCameraStalled(false);
    setIsCameraReady(false);
    setCameraSessionKey((k) => k + 1);
    setIsCameraOpen(true);

    if (!permission?.granted && permission?.canAskAgain !== false) {
      try {
        await requestPermission();
      } catch (e) {
        console.warn('Camera permission request error:', e);
      }
    }
  };

  const handlePermissionPress = async () => {
    if (permission?.canAskAgain) {
      await requestPermission();
    } else {
      await Linking.openSettings();
    }
  };

  const handleRetryCamera = useCallback(() => {
    isScanningLockedRef.current = false;
    isArmedRef.current = false;
    autoRetriedSessionRef.current = false;
    setIsArmed(false);
    setCameraError(null);
    setCameraStalled(false);
    setIsModalReady(false);
    setIsCameraReady(false);
    if (stabilizerRef.current) {
      stabilizerRef.current.reset();
      stabilizerRef.current.clearCooldown();
    }
    setTimeout(() => {
      setCameraSessionKey((k) => k + 1);
      setIsModalReady(true);
    }, 200);
  }, []);

  return (
    <View className="relative w-full">
      {Icon && (
        <View className="absolute left-4 top-1/2 -translate-y-1/2 z-10">
          <Icon size={20} color="#666" />
        </View>
      )}
      
      <TextInput
        id={id}
        value={value ?? ''}
        onChangeText={(text) => {
          if (typeof onChange === 'function') {
            onChange({ target: { value: text } });
          }
          if (typeof onChangeText === 'function') {
            onChangeText(text);
          }
        }}
        onSubmitEditing={(e) => onSubmit && onSubmit(e.nativeEvent.text)}
        placeholder={placeholder}
        placeholderTextColor="#666"
        autoFocus={autoFocus && scannerMode === 'LASER'}
        keyboardType="default"
        autoCapitalize={autoCapitalize}
        returnKeyType="search"
        blurOnSubmit={false}
        className={`w-full bg-black border border-gray-700 rounded-xl py-4 ${Icon ? 'pl-12' : 'pl-4'} ${shouldShowCamera ? 'pr-14' : 'pr-4'} text-white text-lg focus:border-scanner-accent`}
      />

      {shouldShowCamera && (
        <TouchableOpacity 
          onPress={openCamera}
          className="absolute right-2 top-1/2 -translate-y-1/2 p-2 bg-scanner-accent/20 rounded-lg active:opacity-70"
          activeOpacity={0.7}
        >
          <Camera size={24} color="#4ADE80" />
        </TouchableOpacity>
      )}

      {/* Full-Screen Native Camera Modal */}
      <Modal 
        visible={isCameraOpen} 
        animationType="fade" 
        transparent={false}
        statusBarTranslucent={true}
        hardwareAccelerated={true}
        onShow={() => setIsModalReady(true)}
        onRequestClose={() => setIsCameraOpen(false)}
      >
        <View style={styles.modalContainer}>
          <StatusBar barStyle="light-content" translucent backgroundColor="transparent" />

          {!permission ? (
            <View style={styles.centerContainer}>
              <ActivityIndicator size="large" color="#4ADE80" />
              <Text style={styles.initializingText}>Checking camera access...</Text>
            </View>
          ) : !permission.granted ? (
            <SafeAreaView style={styles.permContainer}>
              <TouchableOpacity 
                onPress={() => setIsCameraOpen(false)}
                style={styles.closeBtnCorner}
                activeOpacity={0.7}
              >
                <X size={24} color="#FFF" />
              </TouchableOpacity>
              <AlertTriangle color="#FF3D00" size={56} style={{ marginBottom: 16 }} />
              <Text style={styles.permTitle}>Camera Permission Required</Text>
              <Text style={styles.permDesc}>
                Camera access is required to scan barcodes. Please grant permission to continue.
              </Text>
              <TouchableOpacity onPress={handlePermissionPress} style={styles.permBtn}>
                <Text style={styles.permBtnText}>
                  {permission.canAskAgain ? 'Grant Camera Permission' : 'Open Settings'}
                </Text>
              </TouchableOpacity>
            </SafeAreaView>
          ) : (
            <View style={styles.cameraWrapper}>
              {/* 100% Full-Screen Edge-to-Edge Camera Preview */}
              {canMountCamera && (
                <CameraView
                  key={cameraSessionKey}
                  style={styles.camera}
                  facing={facing}
                  zoom={zoom}
                  enableTorch={isFlashlightEnabled && facing === 'back'}
                  onCameraReady={() => {
                    setIsCameraReady(true);
                    setCameraStalled(false);
                  }}
                  onMountError={(err) => {
                    console.warn('CameraView mount error:', err);
                    setCameraError(err?.message || 'Failed to start camera hardware preview.');
                  }}
                  onBarcodeScanned={handleBarCodeScanned}
                  barcodeScannerSettings={BARCODE_SETTINGS}
                />
              )}

              {/* Loading overlay while camera initializes (or recovery button if CameraX stalled) */}
              {(!isModalReady || !isCameraReady) && !cameraError && (
                <View style={styles.loadingOverlay} pointerEvents={cameraStalled ? 'auto' : 'none'}>
                  <ActivityIndicator size="large" color="#4ADE80" />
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
                  <TouchableOpacity onPress={() => setIsCameraOpen(false)} style={styles.cancelLink} activeOpacity={0.7}>
                    <Text style={styles.cancelLinkText}>Close Scanner</Text>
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
                  {/* Close Button */}
                  <TouchableOpacity 
                    onPress={() => setIsCameraOpen(false)}
                    style={styles.glassIconButton}
                    activeOpacity={0.7}
                  >
                    <X size={22} color="#FFF" />
                  </TouchableOpacity>

                  {/* Mode Switcher: Auto Scan vs Button Mode */}
                  <TouchableOpacity 
                    onPress={handleToggleScanMethod}
                    style={[
                      styles.modeSwitchPill,
                      scanMethod === 'AUTO' ? styles.modeSwitchPillAuto : styles.modeSwitchPillTrigger
                    ]}
                    activeOpacity={0.7}
                  >
                    {scanMethod === 'AUTO' ? (
                      <>
                        <Sparkles size={14} color="#4ADE80" style={{ marginRight: 5 }} />
                        <Text style={styles.modeSwitchTextAuto}>Auto Scan</Text>
                      </>
                    ) : (
                      <>
                        <ScanBarcode size={14} color="#60A5FA" style={{ marginRight: 5 }} />
                        <Text style={styles.modeSwitchTextTrigger}>Button Mode</Text>
                      </>
                    )}
                  </TouchableOpacity>

                  {/* Right Action Icons: Restart Camera, Flash & Flip Camera */}
                  <View style={styles.topRightActions}>
                    <TouchableOpacity 
                      onPress={handleRetryCamera}
                      style={styles.glassIconButton}
                      activeOpacity={0.7}
                    >
                      <RefreshCw size={18} color="#FFF" />
                    </TouchableOpacity>

                    <TouchableOpacity 
                      onPress={toggleFlashlight} 
                      disabled={facing === 'front'}
                      style={[
                        styles.glassIconButton, 
                        isFlashlightEnabled && facing === 'back' && styles.glassIconButtonActive,
                        facing === 'front' && { opacity: 0.35 }
                      ]}
                      activeOpacity={0.7}
                    >
                      {isFlashlightEnabled && facing === 'back' ? (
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
              </SafeAreaView>

              {/* BOTTOM FLOATING CONTROLS OVERLAY */}
              <SafeAreaView edges={['bottom']} pointerEvents="box-none" style={styles.bottomSafeArea}>
                <View pointerEvents="box-none" style={styles.bottomContainer}>
                  {/* Native Zoom Controls Bar */}
                  <CameraZoomBar zoom={zoom} onZoomChange={setZoom} />

                  {/* BUTTON MODE: Floating Scan/Shutter Button */}
                  {scanMethod === 'TRIGGER' && isCameraReady && !cameraError && (
                    <TouchableOpacity
                      onPress={handleTriggerPress}
                      activeOpacity={0.75}
                      style={[
                        styles.triggerShutterBtn,
                        isArmed && styles.triggerShutterBtnArmed
                      ]}
                    >
                      <View style={styles.triggerShutterInner}>
                        <ScanBarcode 
                          size={28} 
                          color={isArmed ? "#000" : "#4ADE80"} 
                        />
                        <Text style={[
                          styles.triggerShutterText,
                          isArmed && styles.triggerShutterTextActive
                        ]}>
                          {isArmed ? "AIMING..." : "SCAN NOW"}
                        </Text>
                      </View>
                    </TouchableOpacity>
                  )}

                  {/* Scanned Feedback Toast or Status Hint */}
                  {scannedFeedback ? (
                    <View style={styles.scannedSuccessPill}>
                      <CheckCircle2 size={16} color="#4ADE80" style={{ marginRight: 6 }} />
                      <Text style={styles.scannedSuccessText} numberOfLines={1}>
                        Scanned: {scannedFeedback}
                      </Text>
                    </View>
                  ) : (
                    <View style={styles.hintPill}>
                      <Text style={styles.hintText}>
                        {scanMethod === 'TRIGGER' 
                          ? 'Tap screen or press SCAN NOW to capture' 
                          : 'Auto scanning: point camera at barcode'}
                      </Text>
                    </View>
                  )}
                </View>
              </SafeAreaView>
            </View>
          )}
        </View>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  modalContainer: {
    flex: 1,
    backgroundColor: '#000',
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
    backgroundColor: '#4ADE80',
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
  cancelLink: {
    marginTop: 16,
    padding: 8,
  },
  cancelLinkText: {
    color: '#6B7280',
    fontSize: 14,
    fontWeight: '600',
  },
  permContainer: {
    flex: 1,
    backgroundColor: '#000',
    justifyContent: 'center',
    alignItems: 'center',
    paddingHorizontal: 24,
    position: 'relative',
  },
  closeBtnCorner: {
    position: 'absolute',
    top: 50,
    right: 20,
    zIndex: 10,
    padding: 8,
  },
  permTitle: {
    color: '#FFF',
    fontSize: 20,
    fontWeight: 'bold',
    marginBottom: 8,
    textAlign: 'center',
  },
  permDesc: {
    color: '#9CA3AF',
    textAlign: 'center',
    marginBottom: 24,
    lineHeight: 20,
    paddingHorizontal: 12,
  },
  permBtn: {
    backgroundColor: '#4ADE80',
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
  modeSwitchPill: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 20,
    borderWidth: 1,
    backgroundColor: 'rgba(20, 20, 20, 0.75)',
  },
  modeSwitchPillAuto: {
    borderColor: '#4ADE80',
    backgroundColor: 'rgba(0, 230, 118, 0.12)',
  },
  modeSwitchPillTrigger: {
    borderColor: '#60A5FA',
    backgroundColor: 'rgba(96, 165, 250, 0.12)',
  },
  modeSwitchTextAuto: {
    color: '#4ADE80',
    fontSize: 13,
    fontWeight: '700',
    letterSpacing: 0.3,
  },
  modeSwitchTextTrigger: {
    color: '#60A5FA',
    fontSize: 13,
    fontWeight: '700',
    letterSpacing: 0.3,
  },
  topRightActions: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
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
  triggerShutterBtn: {
    width: 170,
    height: 52,
    borderRadius: 26,
    backgroundColor: 'rgba(0, 230, 118, 0.15)',
    borderWidth: 2,
    borderColor: '#4ADE80',
    justifyContent: 'center',
    alignItems: 'center',
    shadowColor: '#4ADE80',
    shadowOffset: { width: 0, height: 4 },
    shadowOpacity: 0.35,
    shadowRadius: 8,
    elevation: 6,
  },
  triggerShutterBtnArmed: {
    backgroundColor: '#4ADE80',
    borderColor: '#FFF',
  },
  triggerShutterInner: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  triggerShutterText: {
    color: '#4ADE80',
    fontSize: 14,
    fontWeight: '800',
    letterSpacing: 0.8,
  },
  triggerShutterTextActive: {
    color: '#000',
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
  scannedSuccessPill: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: 'rgba(0, 0, 0, 0.85)',
    paddingHorizontal: 16,
    paddingVertical: 8,
    borderRadius: 18,
    borderWidth: 1,
    borderColor: '#4ADE80',
  },
  scannedSuccessText: {
    color: '#4ADE80',
    fontSize: 13,
    fontWeight: '700',
    maxWidth: 240,
  },
});
