import React, { useEffect, useState, useRef } from 'react';
import {
  Modal,
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
  ActivityIndicator,
  Animated,
  StatusBar,
  TextInput,
  ScrollView,
  KeyboardAvoidingView,
  Platform,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { 
  ServerCrash, 
  RefreshCw, 
  ShieldCheck, 
  Globe, 
  ChevronDown, 
  ChevronUp, 
  CheckCircle2, 
  AlertTriangle,
  RotateCcw,
  X
} from 'lucide-react-native';
import { useServerStatusStore } from '../store/useServerStatusStore';
import { checkServerHealth, getActiveApiUrl, updateApiUrl, DEFAULT_API_URL } from '../api/client';
import { useToastStore } from '../store/useToastStore';

export default function ServerMaintenanceModal() {
  const isServerOffline = useServerStatusStore((state) => state.isServerOffline);
  const offlineReason = useServerStatusStore((state) => state.offlineReason);
  const retryCount = useServerStatusStore((state) => state.retryCount);
  const isChecking = useServerStatusStore((state) => state.isChecking);
  const setChecking = useServerStatusStore((state) => state.setChecking);
  const incrementRetry = useServerStatusStore((state) => state.incrementRetry);
  const setServerOnline = useServerStatusStore((state) => state.setServerOnline);

  const [activeUrl, setActiveUrl] = useState('');
  const [urlInput, setUrlInput] = useState('');
  const [showConfig, setShowConfig] = useState(false);
  const [savingUrl, setSavingUrl] = useState(false);
  const [configFeedback, setConfigFeedback] = useState(null);

  const pulseAnim = useRef(new Animated.Value(1)).current;

  // Sync active URL on mount / when modal appears
  useEffect(() => {
    if (isServerOffline) {
      getActiveApiUrl().then((url) => {
        setActiveUrl(url);
        setUrlInput(url);
      });
    }
  }, [isServerOffline]);

  // Pulsing animation for the graphic ring
  useEffect(() => {
    if (!isServerOffline) {
      pulseAnim.setValue(1);
      return;
    }
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(pulseAnim, {
          toValue: 1.12,
          duration: 1200,
          useNativeDriver: true,
        }),
        Animated.timing(pulseAnim, {
          toValue: 1,
          duration: 1200,
          useNativeDriver: true,
        }),
      ])
    );
    loop.start();
    return () => {
      loop.stop();
    };
  }, [isServerOffline]);

  // Automatic background heartbeat polling every 6 seconds when offline
  useEffect(() => {
    if (!isServerOffline) return;

    const interval = setInterval(async () => {
      try {
        const isHealthy = await checkServerHealth();
        if (isHealthy) {
          useToastStore.getState().showToast('Connection to server restored!', 'success');
        } else {
          incrementRetry();
        }
      } catch (e) {
        incrementRetry();
      }
    }, 6000);

    return () => clearInterval(interval);
  }, [isServerOffline]);

  // Manual Retry Handler
  const handleManualRetry = async () => {
    if (isChecking) return;
    setChecking(true);
    try {
      const isHealthy = await checkServerHealth();
      if (isHealthy) {
        useToastStore.getState().showToast('Connected back to server successfully!', 'success');
      } else {
        incrementRetry();
        useToastStore.getState().showToast('Server still unreachable. Retrying...', 'error');
      }
    } catch (e) {
      incrementRetry();
      useToastStore.getState().showToast('Could not reach server yet.', 'error');
    } finally {
      setChecking(false);
    }
  };

  // Save Custom URL Handler
  const handleSaveUrl = async () => {
    if (!urlInput.trim()) return;
    setSavingUrl(true);
    setConfigFeedback(null);
    try {
      const saved = await updateApiUrl(urlInput.trim());
      setActiveUrl(saved);
      // Immediately test the newly saved URL
      const isHealthy = await checkServerHealth(saved);
      if (isHealthy) {
        setConfigFeedback({ success: true, message: 'Server reached! Online.' });
        useToastStore.getState().showToast('Connected to new Server URL!', 'success');
      } else {
        setConfigFeedback({ success: false, message: 'URL saved, but server is unreachable.' });
      }
    } catch (err) {
      setConfigFeedback({ success: false, message: 'Failed to save URL' });
    } finally {
      setSavingUrl(false);
    }
  };

  const handleResetDefaultUrl = async () => {
    setSavingUrl(true);
    setConfigFeedback(null);
    try {
      const def = await updateApiUrl('');
      setActiveUrl(def);
      setUrlInput(def);
      const isHealthy = await checkServerHealth(def);
      if (isHealthy) {
        setConfigFeedback({ success: true, message: 'Reset to default and server reached!' });
      } else {
        setConfigFeedback({ success: false, message: 'Reset to default, but server is still unreachable.' });
      }
    } catch (err) {
      setConfigFeedback({ success: false, message: 'Error resetting URL' });
    } finally {
      setSavingUrl(false);
    }
  };

  if (!isServerOffline) return null;

  const isGateway = offlineReason === 'gateway_error';
  const isTimeout = offlineReason === 'timeout';

  return (
    <Modal
      visible={isServerOffline}
      animationType="fade"
      transparent={false}
      statusBarTranslucent={true}
      onRequestClose={() => setServerOnline()}
    >
      <StatusBar barStyle="light-content" backgroundColor="#0B0F19" />
      <SafeAreaView style={styles.container} edges={['top', 'bottom', 'left', 'right']}>
        <KeyboardAvoidingView 
          behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
          style={{ flex: 1 }}
        >
          <ScrollView 
            contentContainerStyle={styles.scrollContent} 
            showsVerticalScrollIndicator={false}
            keyboardShouldPersistTaps="handled"
          >
            {/* Top Status Header Bar */}
            <View style={styles.topBar}>
              <View style={styles.statusPill}>
                <View style={styles.pulsingRedDot} />
                <Text style={styles.statusPillText}>
                  STORE SERVER OFFLINE · AUTO-RECONNECTING
                </Text>
              </View>
              <TouchableOpacity
                style={styles.closeBtn}
                onPress={() => setServerOnline()}
                hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}
                activeOpacity={0.7}
              >
                <X size={18} color="#94A3B8" />
              </TouchableOpacity>
            </View>

            {/* Center Content Graphic */}
            <View style={styles.centerCard}>
              <Animated.View style={[styles.outerRing, { transform: [{ scale: pulseAnim }] }]}>
                <View style={styles.middleRing}>
                  <View style={styles.innerCircle}>
                    <ServerCrash size={40} color="#EF4444" strokeWidth={1.8} />
                  </View>
                </View>
              </Animated.View>

              {/* Title & Description */}
              <Text style={styles.mainTitle}>Store Server Unreachable</Text>
              <Text style={styles.subTitle}>
                {isGateway 
                  ? 'Cloudflare or Backend service is unavailable (Error 502/503). Syncing & Live orders are paused.'
                  : isTimeout
                  ? 'Request to the store backend timed out. Checking server heartbeat...'
                  : 'Cannot reach the backend server. Please check if your computer / local server is running or Wi-Fi is connected.'}
              </Text>

              {/* Active Target URL Pill */}
              <View style={styles.urlPill}>
                <Globe size={13} color="#94A3B8" style={{ marginRight: 6 }} />
                <Text style={styles.urlPillText} numberOfLines={1} ellipsizeMode="middle">
                  Target: {activeUrl || DEFAULT_API_URL}
                </Text>
              </View>

              {/* Heartbeat Status Card */}
              <View style={styles.heartbeatCard}>
                <View style={styles.heartbeatRow}>
                  <ActivityIndicator size="small" color="#4ADE80" style={{ marginRight: 8 }} />
                  <Text style={styles.heartbeatText}>
                    Heartbeat check active ({retryCount} {retryCount === 1 ? 'attempt' : 'attempts'})
                  </Text>
                </View>
                <Text style={styles.heartbeatSub}>
                  Screen will automatically disappear as soon as the server comes back online.
                </Text>
              </View>

              {/* Manual Reconnect Button */}
              <TouchableOpacity
                style={[styles.retryBtn, isChecking && { opacity: 0.7 }]}
                activeOpacity={0.85}
                onPress={handleManualRetry}
                disabled={isChecking}
              >
                {isChecking ? (
                  <ActivityIndicator size="small" color="#000000" style={{ marginRight: 8 }} />
                ) : (
                  <RefreshCw size={18} color="#000000" style={{ marginRight: 8 }} />
                )}
                <Text style={styles.retryBtnText}>
                  {isChecking ? 'Checking Server…' : 'Tap to Reconnect Now'}
                </Text>
              </TouchableOpacity>

              {/* Dismiss / Continue in App Button */}
              <TouchableOpacity
                style={styles.dismissBtn}
                activeOpacity={0.7}
                onPress={() => setServerOnline()}
              >
                <Text style={styles.dismissBtnText}>Dismiss & Continue in App</Text>
              </TouchableOpacity>

              {/* Server URL Settings Accordion */}
              <TouchableOpacity
                style={styles.accordionHeader}
                activeOpacity={0.7}
                onPress={() => setShowConfig(!showConfig)}
              >
                <Text style={styles.accordionHeaderText}>
                  {showConfig ? 'Hide Server Configuration' : 'Configure Server API URL'}
                </Text>
                {showConfig ? (
                  <ChevronUp size={16} color="#94A3B8" />
                ) : (
                  <ChevronDown size={16} color="#94A3B8" />
                )}
              </TouchableOpacity>

              {showConfig && (
                <View style={styles.configContainer}>
                  <Text style={styles.configLabel}>Backend API Endpoint URL:</Text>
                  <TextInput
                    style={styles.configInput}
                    value={urlInput}
                    onChangeText={setUrlInput}
                    placeholder="https://exidash.feroxtimes.com/api"
                    placeholderTextColor="#64748B"
                    autoCapitalize="none"
                    autoCorrect={false}
                  />

                  {configFeedback && (
                    <View style={[
                      styles.feedbackBox, 
                      configFeedback.success ? styles.feedbackSuccess : styles.feedbackError
                    ]}>
                      {configFeedback.success ? (
                        <CheckCircle2 size={14} color="#4ADE80" style={{ marginRight: 6 }} />
                      ) : (
                        <AlertTriangle size={14} color="#EF4444" style={{ marginRight: 6 }} />
                      )}
                      <Text style={[
                        styles.feedbackText,
                        configFeedback.success ? { color: '#4ADE80' } : { color: '#FCA5A5' }
                      ]}>
                        {configFeedback.message}
                      </Text>
                    </View>
                  )}

                  <View style={styles.configBtnRow}>
                    <TouchableOpacity
                      style={[styles.saveBtn, savingUrl && { opacity: 0.6 }]}
                      onPress={handleSaveUrl}
                      disabled={savingUrl}
                    >
                      {savingUrl ? (
                        <ActivityIndicator size="small" color="#000000" />
                      ) : (
                        <Text style={styles.saveBtnText}>Save & Test</Text>
                      )}
                    </TouchableOpacity>

                    <TouchableOpacity
                      style={styles.resetBtn}
                      onPress={handleResetDefaultUrl}
                      disabled={savingUrl}
                    >
                      <RotateCcw size={14} color="#94A3B8" style={{ marginRight: 4 }} />
                      <Text style={styles.resetBtnText}>Reset</Text>
                    </TouchableOpacity>
                  </View>
                </View>
              )}
            </View>

            {/* Bottom Security / Status Footer */}
            <View style={styles.bottomBadge}>
              <ShieldCheck size={14} color="#64748B" style={{ marginRight: 6 }} />
              <Text style={styles.bottomBadgeText}>
                FinovaPOS Store Ops System · Barcode scans & session are protected
              </Text>
            </View>
          </ScrollView>
        </KeyboardAvoidingView>
      </SafeAreaView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0B0F19',
  },
  scrollContent: {
    flexGrow: 1,
    justifyContent: 'space-between',
    paddingHorizontal: 20,
    paddingVertical: 14,
  },
  topBar: {
    alignItems: 'center',
    justifyContent: 'center',
    paddingTop: 8,
    position: 'relative',
    minHeight: 36,
  },
  closeBtn: {
    position: 'absolute',
    right: 0,
    top: 6,
    padding: 6,
    borderRadius: 20,
    backgroundColor: '#1E293B',
    borderWidth: 1,
    borderColor: '#334155',
  },
  statusPill: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: 'rgba(239, 68, 68, 0.12)',
    borderWidth: 1,
    borderColor: 'rgba(239, 68, 68, 0.35)',
    paddingHorizontal: 14,
    paddingVertical: 6,
    borderRadius: 20,
  },
  pulsingRedDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
    backgroundColor: '#EF4444',
    marginRight: 8,
  },
  statusPillText: {
    color: '#FCA5A5',
    fontSize: 11,
    fontWeight: '800',
    letterSpacing: 0.5,
  },
  centerCard: {
    alignItems: 'center',
    paddingHorizontal: 10,
    marginVertical: 16,
  },
  outerRing: {
    width: 130,
    height: 130,
    borderRadius: 65,
    backgroundColor: 'rgba(239, 68, 68, 0.08)',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 20,
  },
  middleRing: {
    width: 96,
    height: 96,
    borderRadius: 48,
    backgroundColor: 'rgba(239, 68, 68, 0.16)',
    alignItems: 'center',
    justifyContent: 'center',
  },
  innerCircle: {
    width: 68,
    height: 68,
    borderRadius: 34,
    backgroundColor: '#1E293B',
    borderWidth: 1,
    borderColor: 'rgba(239, 68, 68, 0.45)',
    alignItems: 'center',
    justifyContent: 'center',
    shadowColor: '#EF4444',
    shadowOffset: { width: 0, height: 4 },
    shadowOpacity: 0.35,
    shadowRadius: 10,
    elevation: 8,
  },
  mainTitle: {
    fontSize: 23,
    fontWeight: '800',
    color: '#F8FAFC',
    textAlign: 'center',
    marginBottom: 8,
    letterSpacing: -0.3,
  },
  subTitle: {
    fontSize: 13.5,
    lineHeight: 20,
    color: '#94A3B8',
    textAlign: 'center',
    marginBottom: 16,
    paddingHorizontal: 8,
  },
  urlPill: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#1E293B',
    paddingHorizontal: 12,
    paddingVertical: 5,
    borderRadius: 16,
    marginBottom: 18,
    maxWidth: '92%',
  },
  urlPillText: {
    color: '#CBD5E1',
    fontSize: 11.5,
    fontWeight: '600',
  },
  heartbeatCard: {
    width: '100%',
    backgroundColor: '#111827',
    borderWidth: 1,
    borderColor: '#1F2937',
    borderRadius: 14,
    paddingVertical: 12,
    paddingHorizontal: 16,
    alignItems: 'center',
    marginBottom: 18,
  },
  heartbeatRow: {
    flexDirection: 'row',
    alignItems: 'center',
    marginBottom: 4,
  },
  heartbeatText: {
    color: '#F3F4F6',
    fontSize: 13,
    fontWeight: '700',
  },
  heartbeatSub: {
    color: '#6B7280',
    fontSize: 11.5,
    textAlign: 'center',
  },
  retryBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#4ADE80', // Store App neon accent
    paddingVertical: 14,
    paddingHorizontal: 28,
    borderRadius: 14,
    width: '100%',
    shadowColor: '#4ADE80',
    shadowOffset: { width: 0, height: 4 },
    shadowOpacity: 0.35,
    shadowRadius: 8,
    elevation: 4,
  },
  retryBtnText: {
    color: '#000000',
    fontSize: 15,
    fontWeight: '800',
    letterSpacing: 0.2,
  },
  dismissBtn: {
    marginTop: 10,
    paddingVertical: 11,
    paddingHorizontal: 20,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#334155',
    backgroundColor: 'rgba(255, 255, 255, 0.05)',
    alignItems: 'center',
    width: '100%',
  },
  dismissBtnText: {
    color: '#94A3B8',
    fontSize: 13,
    fontWeight: '600',
  },
  accordionHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 18,
    paddingVertical: 8,
    gap: 4,
  },
  accordionHeaderText: {
    color: '#94A3B8',
    fontSize: 12.5,
    fontWeight: '600',
  },
  configContainer: {
    width: '100%',
    backgroundColor: '#161E2E',
    borderWidth: 1,
    borderColor: '#2D3748',
    borderRadius: 12,
    padding: 14,
    marginTop: 10,
  },
  configLabel: {
    color: '#CBD5E1',
    fontSize: 12,
    fontWeight: '600',
    marginBottom: 6,
  },
  configInput: {
    backgroundColor: '#0F172A',
    borderWidth: 1,
    borderColor: '#334155',
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 10,
    color: '#FFFFFF',
    fontSize: 13,
    marginBottom: 10,
  },
  feedbackBox: {
    flexDirection: 'row',
    alignItems: 'center',
    padding: 8,
    borderRadius: 6,
    marginBottom: 10,
  },
  feedbackSuccess: {
    backgroundColor: 'rgba(0, 230, 118, 0.12)',
  },
  feedbackError: {
    backgroundColor: 'rgba(239, 68, 68, 0.12)',
  },
  feedbackText: {
    fontSize: 11.5,
    fontWeight: '600',
    flex: 1,
  },
  configBtnRow: {
    flexDirection: 'row',
    gap: 8,
  },
  saveBtn: {
    flex: 2,
    backgroundColor: '#4ADE80',
    paddingVertical: 10,
    borderRadius: 8,
    alignItems: 'center',
    justifyContent: 'center',
  },
  saveBtnText: {
    color: '#000000',
    fontSize: 12.5,
    fontWeight: '700',
  },
  resetBtn: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#1E293B',
    borderWidth: 1,
    borderColor: '#334155',
    paddingVertical: 10,
    borderRadius: 8,
  },
  resetBtnText: {
    color: '#94A3B8',
    fontSize: 12,
    fontWeight: '600',
  },
  bottomBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    paddingTop: 12,
    paddingBottom: 4,
  },
  bottomBadgeText: {
    color: '#64748B',
    fontSize: 11,
    fontWeight: '500',
    textAlign: 'center',
  },
});
