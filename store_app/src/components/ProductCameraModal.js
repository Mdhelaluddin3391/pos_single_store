import React, { useState, useRef, useEffect } from 'react';
import {
  View,
  Text,
  Modal,
  TouchableOpacity,
  Image,
  ActivityIndicator,
  StyleSheet,
  StatusBar,
  Dimensions,
  Linking,
  Alert,
  AppState
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { CameraView, useCameraPermissions } from 'expo-camera';
import { X, Zap, ZapOff, Camera, RefreshCw, Check, AlertTriangle, SwitchCamera } from 'lucide-react-native';
import CameraZoomBar from './CameraZoomBar';
import { usePosDisplayStore } from '../store/usePosDisplayStore';

const { width, height } = Dimensions.get('window');

export default function ProductCameraModal({
  isOpen,
  onClose,
  onPhotoCaptured,
  productName = 'Product'
}) {
  const [permission, requestPermission] = useCameraPermissions();
  const isQrModalVisible = usePosDisplayStore(state => state.isModalVisible);
  const [isModalReady, setIsModalReady] = useState(false);
  const [isCameraReady, setIsCameraReady] = useState(false);
  const [isAppActive, setIsAppActive] = useState(AppState.currentState === 'active');
  const [cameraSessionKey, setCameraSessionKey] = useState(0);
  const [cameraStalled, setCameraStalled] = useState(false);
  const [cameraError, setCameraError] = useState(null);
  const [facing, setFacing] = useState('back');
  const [isTorchOn, setIsTorchOn] = useState(false);
  const [isCapturing, setIsCapturing] = useState(false);
  const [capturedPhoto, setCapturedPhoto] = useState(null);
  const [isSaving, setIsSaving] = useState(false);
  const [zoom, setZoom] = useState(0);
  const cameraRef = useRef(null);
  const autoRetriedSessionRef = useRef(false);

  const canMountCamera = isOpen && isModalReady && isAppActive && !isQrModalVisible && !capturedPhoto && !cameraError;

  // Release CameraX cleanly when app goes background / screen locks, and remount on return
  useEffect(() => {
    const sub = AppState.addEventListener('change', (nextState) => {
      const active = nextState === 'active';
      setIsAppActive(active);
      if (!active) {
        setIsCameraReady(false);
        setCameraStalled(false);
      } else if (isOpen && !capturedPhoto) {
        setCameraError(null);
        setIsCameraReady(false);
        setCameraStalled(false);
        autoRetriedSessionRef.current = false;
        setCameraSessionKey((k) => k + 1);
      }
    });
    return () => sub.remove();
  }, [isOpen, capturedPhoto]);

  // Handle permission request when modal opens
  useEffect(() => {
    if (isOpen) {
      if (!permission) {
        requestPermission().catch(() => {});
      } else if (!permission.granted && permission.canAskAgain) {
        requestPermission().catch(() => {});
      }
    }
  }, [isOpen, permission]);

  // Safe Android surface settlement: ensures Modal window transition finishes before CameraX mounts
  useEffect(() => {
    let timer;
    if (isOpen && isAppActive && !isQrModalVisible && !capturedPhoto) {
      setIsCameraReady(false);
      setCameraStalled(false);
      timer = setTimeout(() => {
        setCameraSessionKey((k) => k + 1);
        setIsModalReady(true);
      }, 150);
    } else {
      setIsModalReady(false);
      setIsCameraReady(false);
      setCameraStalled(false);
      if (!isOpen) {
        autoRetriedSessionRef.current = false;
        setCameraError(null);
      }
    }
    return () => {
      if (timer) clearTimeout(timer);
    };
  }, [isOpen, isAppActive, isQrModalVisible, capturedPhoto]);

  // Watchdog: if CameraX stalls on black screen, auto-remount once then show Retry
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

  // Clean reset when modal closes
  useEffect(() => {
    if (!isOpen) {
      setCapturedPhoto(null);
      setIsCapturing(false);
      setIsTorchOn(false);
      setZoom(0);
      setIsSaving(false);
    }
  }, [isOpen]);

  const handleCapture = async () => {
    if (!cameraRef.current || isCapturing) return;
    try {
      setIsCapturing(true);
      const photo = await cameraRef.current.takePictureAsync({
        quality: 0.85,
        skipProcessing: false,
        base64: true,
      });
      setCapturedPhoto(photo);
    } catch (err) {
      console.warn('Failed to take picture:', err);
    } finally {
      setIsCapturing(false);
    }
  };

  const handleRetake = () => {
    setCapturedPhoto(null);
    setIsCapturing(false);
    setIsSaving(false);
  };

  const handleConfirm = async () => {
    if (!capturedPhoto || isSaving) return;
    if (typeof onPhotoCaptured === 'function') {
      try {
        setIsSaving(true);
        await onPhotoCaptured(capturedPhoto, 'center');
        onClose();
      } catch (err) {
        console.warn('Failed to save captured photo:', err);
        Alert.alert('Upload Failed', err?.message || 'Could not save product photo. Please try again.');
      } finally {
        setIsSaving(false);
      }
    } else {
      onClose();
    }
  };

  if (!isOpen) return null;

  return (
    <Modal
      visible={isOpen}
      animationType="slide"
      transparent={false}
      statusBarTranslucent={true}
      hardwareAccelerated={true}
      onShow={() => setIsModalReady(true)}
      onRequestClose={onClose}
    >
      <View style={styles.container}>
        <StatusBar barStyle="light-content" backgroundColor="#000" />

        {/* 1. PERMISSION CHECK */}
        {!permission ? (
          <View style={styles.centerContainer}>
            <ActivityIndicator size="large" color="#00E676" />
          </View>
        ) : !permission.granted ? (
          <SafeAreaView style={styles.centerContainer}>
            <TouchableOpacity onPress={onClose} style={styles.closeBtnCorner}>
              <X size={26} color="#FFF" />
            </TouchableOpacity>
            <AlertTriangle color="#FF9100" size={54} style={{ marginBottom: 16 }} />
            <Text style={styles.permTitle}>Camera Permission Required</Text>
            <Text style={styles.permSub}>
              Camera permission is required to photograph product packets for catalog & customer app.
            </Text>
            <TouchableOpacity
              onPress={() => (permission.canAskAgain ? requestPermission() : Linking.openSettings())}
              style={styles.permBtn}
            >
              <Text style={styles.permBtnText}>
                {permission.canAskAgain ? 'Grant Permission' : 'Open Settings'}
              </Text>
            </TouchableOpacity>
          </SafeAreaView>
        ) : capturedPhoto ? (
          /* 2. PHOTO PREVIEW SCREEN (EXACT 1:1 SQUARE MATCHING VIEWFINDER - ZERO ZOOM OUT) */
          <View style={styles.container}>
            {/* Top Solid Black Mask Bar */}
            <SafeAreaView style={styles.topMask}>
              <View style={styles.topBar}>
                <View>
                  <Text style={styles.topBarTitle}>Photo Preview</Text>
                  <Text style={styles.topBarSub} numberOfLines={1}>{productName}</Text>
                </View>
                <TouchableOpacity onPress={onClose} style={styles.iconCircle}>
                  <X size={20} color="#FFF" />
                </TouchableOpacity>
              </View>
              <View style={styles.topMaskHintRow}>
                <Text style={styles.topMaskHintText}>Exact 1:1 Product Framing</Text>
              </View>
            </SafeAreaView>

            {/* Middle 1:1 Square Photo Window (Same dimensions as viewfinder, resizeMode="cover" - NO ZOOM OUT) */}
            <View style={styles.squarePreviewWindow}>
              <Image
                source={{ uri: capturedPhoto.uri }}
                style={styles.previewImageCover}
                resizeMode="cover"
              />
              {/* Corner Brackets */}
              <View style={[styles.corner, styles.cornerTL]} pointerEvents="none" />
              <View style={[styles.corner, styles.cornerTR]} pointerEvents="none" />
              <View style={[styles.corner, styles.cornerBL]} pointerEvents="none" />
              <View style={[styles.corner, styles.cornerBR]} pointerEvents="none" />

              <View style={styles.squareApertureBadge} pointerEvents="none">
                <Text style={styles.squareApertureBadgeText}>1:1 SQUARE CAPTURE</Text>
              </View>
            </View>

            {/* Bottom Solid Black Mask with Direct Actions */}
            <SafeAreaView style={styles.bottomPreviewMask}>
              <View style={styles.previewActionRow}>
                <TouchableOpacity
                  onPress={handleRetake}
                  style={styles.retakeBtn}
                  activeOpacity={0.7}
                >
                  <RefreshCw size={18} color="#FFF" style={{ marginRight: 8 }} />
                  <Text style={styles.retakeBtnText}>Retake</Text>
                </TouchableOpacity>

                <TouchableOpacity
                  onPress={handleConfirm}
                  disabled={isSaving}
                  style={[styles.confirmBtn, isSaving && { opacity: 0.7 }]}
                  activeOpacity={0.7}
                >
                  {isSaving ? (
                    <>
                      <ActivityIndicator size="small" color="#000" style={{ marginRight: 8 }} />
                      <Text style={styles.confirmBtnText}>Saving Photo...</Text>
                    </>
                  ) : (
                    <>
                      <Check size={20} color="#000" style={{ marginRight: 8 }} />
                      <Text style={styles.confirmBtnText}>Save & Upload</Text>
                    </>
                  )}
                </TouchableOpacity>
              </View>
              <Text style={styles.previewFooterNote}>
                Photo will be automatically saved in 1:1 WebP format
              </Text>
            </SafeAreaView>
          </View>
        ) : (
          /* 3. LIVE CAMERA VIEW */
          <View style={styles.cameraWrapper}>
            {canMountCamera && (
              <CameraView
                key={cameraSessionKey}
                ref={cameraRef}
                style={styles.camera}
                facing={facing}
                zoom={zoom}
                enableTorch={isTorchOn && facing === 'back'}
                onCameraReady={() => {
                  setIsCameraReady(true);
                  setCameraStalled(false);
                }}
                onMountError={(err) => {
                  console.warn('ProductCameraModal mount error:', err);
                  setCameraError(err?.message || 'Failed to start camera hardware preview.');
                }}
              />
            )}

            {/* Loading overlay while camera initializes */}
            {(!isModalReady || !isCameraReady) && !cameraError && (
              <View style={styles.loadingOverlay} pointerEvents={cameraStalled ? 'auto' : 'none'}>
                <ActivityIndicator size="large" color="#00E676" />
                <Text style={styles.loadingText}>
                  {cameraStalled ? 'Camera preview paused or blocked' : 'Initializing camera...'}
                </Text>
                {cameraStalled && (
                  <TouchableOpacity
                    onPress={() => {
                      autoRetriedSessionRef.current = false;
                      setCameraError(null);
                      setCameraStalled(false);
                      setIsModalReady(false);
                      setIsCameraReady(false);
                      setTimeout(() => {
                        setCameraSessionKey((k) => k + 1);
                        setIsModalReady(true);
                      }, 200);
                    }}
                    style={[styles.retryBtn, { marginTop: 12 }]}
                    activeOpacity={0.8}
                  >
                    <RefreshCw size={18} color="#000" style={{ marginRight: 8 }} />
                    <Text style={styles.retryBtnText}>Restart Camera</Text>
                  </TouchableOpacity>
                )}
              </View>
            )}

            {/* Hardware mount error overlay */}
            {cameraError && (
              <View style={styles.errorOverlay}>
                <AlertTriangle color="#FF3D00" size={54} style={{ marginBottom: 16 }} />
                <Text style={styles.errorTitle}>Camera Error</Text>
                <Text style={styles.errorDesc}>{cameraError}</Text>
                <TouchableOpacity 
                  onPress={() => {
                    setCameraError(null);
                    setIsModalReady(false);
                    setIsCameraReady(false);
                    setTimeout(() => setIsModalReady(true), 200);
                  }} 
                  style={styles.retryBtn} 
                  activeOpacity={0.8}
                >
                  <RefreshCw size={18} color="#000" style={{ marginRight: 8 }} />
                  <Text style={styles.retryBtnText}>Retry Camera</Text>
                </TouchableOpacity>
              </View>
            )}

            {/* 1:1 Square Letterbox Mask: Solid black top & bottom, crisp 1:1 square camera aperture in center */}
            <View style={StyleSheet.absoluteFill} pointerEvents="box-none">
              {/* Top Solid Black Mask Bar */}
              <SafeAreaView style={styles.topMask}>
                <View style={styles.topBar}>
                  <View>
                    <Text style={styles.topBarTitle}>1:1 Square Studio</Text>
                    <Text style={styles.topBarSub} numberOfLines={1}>{productName}</Text>
                  </View>
                  <View style={{ flexDirection: 'row', gap: 10 }}>
                    <TouchableOpacity
                      onPress={() => setFacing((prev) => (prev === 'back' ? 'front' : 'back'))}
                      style={styles.iconCircle}
                      activeOpacity={0.7}
                    >
                      <SwitchCamera size={20} color="#FFF" />
                    </TouchableOpacity>
                    <TouchableOpacity
                      onPress={() => setIsTorchOn(!isTorchOn)}
                      disabled={facing === 'front'}
                      style={[styles.iconCircle, isTorchOn && facing === 'back' && styles.torchActive, facing === 'front' && { opacity: 0.35 }]}
                      activeOpacity={0.7}
                    >
                      {isTorchOn && facing === 'back' ? <Zap size={20} color="#FFD700" /> : <ZapOff size={20} color="#FFF" />}
                    </TouchableOpacity>
                    <TouchableOpacity onPress={onClose} style={styles.iconCircle} activeOpacity={0.7}>
                      <X size={20} color="#FFF" />
                    </TouchableOpacity>
                  </View>
                </View>
                <View style={styles.topMaskHintRow}>
                  <Text style={styles.topMaskHintText}>Align packet inside 1:1 square frame</Text>
                </View>
              </SafeAreaView>

              {/* 1:1 Square Camera Aperture (Clear viewport) */}
              <View style={styles.squareWindow} pointerEvents="none">
                <View style={[styles.corner, styles.cornerTL]} />
                <View style={[styles.corner, styles.cornerTR]} />
                <View style={[styles.corner, styles.cornerBL]} />
                <View style={[styles.corner, styles.cornerBR]} />

                {/* Subtle Rule-of-Thirds Grid */}
                <View style={styles.gridLineH1} />
                <View style={styles.gridLineH2} />
                <View style={styles.gridLineV1} />
                <View style={styles.gridLineV2} />

                <View style={styles.squareApertureBadge}>
                  <Text style={styles.squareApertureBadgeText}>1:1 SQUARE CAMERA</Text>
                </View>
              </View>

              {/* Bottom Solid Black Mask Area */}
              <SafeAreaView style={styles.bottomMask} pointerEvents="box-none">
                <View style={styles.zoomWrapper} pointerEvents="box-none">
                  <CameraZoomBar zoom={zoom} onZoomChange={setZoom} />
                </View>

                <View style={styles.shutterBar}>
                  <TouchableOpacity
                    onPress={handleCapture}
                    disabled={isCapturing}
                    activeOpacity={0.7}
                    style={styles.shutterOuter}
                  >
                    <View style={styles.shutterInner}>
                      {isCapturing ? (
                        <ActivityIndicator size="small" color="#000" />
                      ) : (
                        <Camera size={26} color="#000" />
                      )}
                    </View>
                  </TouchableOpacity>
                  <Text style={styles.shutterLabel}>Tap Shutter to Capture 1:1 Photo</Text>
                </View>
              </SafeAreaView>
            </View>
          </View>
        )}
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#000',
  },
  centerContainer: {
    flex: 1,
    backgroundColor: '#000',
    alignItems: 'center',
    justifyContent: 'center',
    padding: 24,
  },
  closeBtnCorner: {
    position: 'absolute',
    top: 50,
    right: 20,
    padding: 8,
  },
  permTitle: {
    color: '#FFF',
    fontSize: 20,
    fontWeight: 'bold',
    marginBottom: 8,
  },
  permSub: {
    color: '#AAA',
    textAlign: 'center',
    fontSize: 14,
    lineHeight: 20,
    marginBottom: 24,
  },
  permBtn: {
    backgroundColor: '#00E676',
    paddingHorizontal: 24,
    paddingVertical: 12,
    borderRadius: 12,
  },
  permBtnText: {
    color: '#000',
    fontWeight: 'bold',
    fontSize: 15,
  },
  topMask: {
    flex: 1,
    backgroundColor: '#000',
    justifyContent: 'space-between',
    zIndex: 10,
  },
  topMaskHintRow: {
    alignItems: 'center',
    paddingBottom: 8,
  },
  topMaskHintText: {
    color: '#00E676',
    fontSize: 12,
    fontWeight: '700',
    letterSpacing: 0.5,
    textTransform: 'uppercase',
  },
  topBar: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 16,
    paddingVertical: 12,
    backgroundColor: '#000',
  },
  topBarTitle: {
    color: '#FFF',
    fontSize: 16,
    fontWeight: 'bold',
  },
  topBarSub: {
    color: '#00E676',
    fontSize: 12,
    fontWeight: '600',
    marginTop: 2,
    maxWidth: width * 0.65,
  },
  iconCircle: {
    width: 38,
    height: 38,
    borderRadius: 19,
    backgroundColor: '#222',
    alignItems: 'center',
    justifyContent: 'center',
  },
  torchActive: {
    backgroundColor: '#FFD70030',
    borderColor: '#FFD700',
    borderWidth: 1,
  },
  squareWindow: {
    width: width,
    height: width, // Exact 1:1 square aperture
    position: 'relative',
    borderTopWidth: 1,
    borderBottomWidth: 1,
    borderColor: 'rgba(0, 230, 118, 0.4)',
  },
  corner: {
    position: 'absolute',
    width: 28,
    height: 28,
    borderColor: '#00E676',
  },
  cornerTL: { top: 0, left: 0, borderTopWidth: 3.5, borderLeftWidth: 3.5 },
  cornerTR: { top: 0, right: 0, borderTopWidth: 3.5, borderRightWidth: 3.5 },
  cornerBL: { bottom: 0, left: 0, borderBottomWidth: 3.5, borderLeftWidth: 3.5 },
  cornerBR: { bottom: 0, right: 0, borderBottomWidth: 3.5, borderRightWidth: 3.5 },
  gridLineH1: {
    position: 'absolute',
    top: '33.33%',
    left: 0,
    right: 0,
    height: 1,
    backgroundColor: 'rgba(255, 255, 255, 0.12)',
  },
  gridLineH2: {
    position: 'absolute',
    top: '66.66%',
    left: 0,
    right: 0,
    height: 1,
    backgroundColor: 'rgba(255, 255, 255, 0.12)',
  },
  gridLineV1: {
    position: 'absolute',
    left: '33.33%',
    top: 0,
    bottom: 0,
    width: 1,
    backgroundColor: 'rgba(255, 255, 255, 0.12)',
  },
  gridLineV2: {
    position: 'absolute',
    left: '66.66%',
    top: 0,
    bottom: 0,
    width: 1,
    backgroundColor: 'rgba(255, 255, 255, 0.12)',
  },
  squareApertureBadge: {
    position: 'absolute',
    bottom: 12,
    alignSelf: 'center',
    backgroundColor: 'rgba(0, 0, 0, 0.7)',
    paddingHorizontal: 12,
    paddingVertical: 4,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: 'rgba(0, 230, 118, 0.5)',
  },
  squareApertureBadgeText: {
    color: '#00E676',
    fontSize: 10,
    fontWeight: 'bold',
    letterSpacing: 1,
  },
  bottomMask: {
    flex: 1,
    backgroundColor: '#000',
    justifyContent: 'space-between',
    paddingTop: 10,
    zIndex: 10,
  },
  zoomWrapper: {
    paddingHorizontal: 16,
    width: '100%',
    alignItems: 'center',
  },
  shutterBar: {
    alignItems: 'center',
    paddingBottom: 24,
    backgroundColor: 'rgba(0,0,0,0.45)',
    paddingTop: 12,
    width: '100%',
  },
  shutterOuter: {
    width: 76,
    height: 76,
    borderRadius: 38,
    borderWidth: 4,
    borderColor: '#00E676',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: 'rgba(0, 230, 118, 0.2)',
  },
  shutterInner: {
    width: 58,
    height: 58,
    borderRadius: 29,
    backgroundColor: '#00E676',
    alignItems: 'center',
    justifyContent: 'center',
  },
  shutterLabel: {
    color: '#AAA',
    fontSize: 12,
    marginTop: 8,
    fontWeight: '600',
  },
  squarePreviewWindow: {
    width: width,
    height: width, // Exactly matches squareWindow (1:1 square)
    position: 'relative',
    backgroundColor: '#000',
    overflow: 'hidden',
  },
  previewImageCover: {
    width: '100%',
    height: '100%',
  },
  bottomPreviewMask: {
    flex: 1,
    backgroundColor: '#000',
    justifyContent: 'center',
    paddingHorizontal: 16,
    paddingVertical: 14,
    zIndex: 10,
  },
  previewActionRow: {
    flexDirection: 'row',
    gap: 12,
    width: '100%',
  },
  previewFooterNote: {
    color: '#666',
    fontSize: 11,
    textAlign: 'center',
    marginTop: 12,
    fontWeight: '500',
  },
  retakeBtn: {
    flex: 1,
    backgroundColor: '#2C2C2C',
    paddingVertical: 14,
    borderRadius: 12,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 1,
    borderColor: '#444',
  },
  retakeBtnText: {
    color: '#FFF',
    fontSize: 15,
    fontWeight: 'bold',
  },
  confirmBtn: {
    flex: 1.5,
    backgroundColor: '#00E676',
    paddingVertical: 14,
    borderRadius: 12,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
  },
  confirmBtnText: {
    color: '#000',
    fontSize: 15,
    fontWeight: 'bold',
  },
  cameraWrapper: {
    ...StyleSheet.absoluteFillObject,
    backgroundColor: '#000',
    overflow: 'hidden',
  },
  camera: {
    ...StyleSheet.absoluteFillObject,
    width: '100%',
    height: '100%',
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
});
