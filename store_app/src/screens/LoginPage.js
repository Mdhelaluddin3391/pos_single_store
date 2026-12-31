import React, { useState, useEffect } from 'react';
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  ActivityIndicator,
  Modal,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
} from 'react-native';
import {
  api,
  storeApi,
  getActiveApiUrl,
  updateApiUrl,
  testApiConnection,
} from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useSettingsStore } from '../store/useSettingsStore';
import { isUserAllowedStoreApp, WEB_ONLY_ROLES } from '../config/rbac';
import { Package, Server, CheckCircle2, XCircle, RefreshCw, X, Phone, Mail, QrCode, KeyRound } from 'lucide-react-native';
import OtpBoxInput from '../components/OtpBoxInput';

export default function LoginPage() {
  const [loginMode, setLoginMode] = useState('PAIR'); // 'PAIR' (POS PC 6-digit code) | 'PHONE' (Mobile + OTP)
  const [pairEmail, setPairEmail] = useState('');
  const [pairOtp, setPairOtp] = useState('');
  const [phone, setPhone] = useState('');
  const [otp, setOtp] = useState('');
  const [step, setStep] = useState(1); // 1 = Mobile, 2 = 4-digit OTP
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  // Server URL Settings Modal
  const [showServerModal, setShowServerModal] = useState(false);
  const [serverUrlInput, setServerUrlInput] = useState('');
  const [activeUrl, setActiveUrl] = useState('');
  const [testingConnection, setTestingConnection] = useState(false);
  const [testResult, setTestResult] = useState(null);

  const login = useAuthStore((state) => state.login);
  const setPairedMeta = useAuthStore((state) => state.setPairedMeta);
  const setCounterName = useSettingsStore((state) => state.setCounterName);
  const setCounters = useSettingsStore((state) => state.setCounters);

  const handlePairLogin = async () => {
    const cleanEmail = pairEmail.trim().toLowerCase();
    const cleanCode = pairOtp.replace(/\D+/g, '').slice(0, 6);
    if (!cleanEmail || !cleanEmail.includes('@')) {
      setError('Enter your staff email address (added in Team & Roles on POS PC).');
      return;
    }
    if (cleanCode.length !== 6) {
      setError('Enter the 6-digit Pairing Code shown on your store POS PC.');
      return;
    }
    setLoading(true);
    setError('');
    try {
      const res = await storeApi.post('/auth/store-app/pair-login/', {
        email: cleanEmail,
        otp: cleanCode,
        device_name: `${Platform.OS === 'ios' ? 'iPhone' : 'Android'} Store App`,
      });
      const data = res?.data || {};
      const token = data.token || data.access;
      const user = data.user;
      if (!token || !user) {
        setError('Unexpected response from store server.');
        return;
      }
      if (!isUserAllowedStoreApp(user)) {
        const role = (user.role || '').toUpperCase();
        setError(
          WEB_ONLY_ROLES.includes(role)
            ? 'This role uses the Desktop POS software only.'
            : 'This account does not have Store App access.'
        );
        return;
      }
      const pStore = data.store || null;
      const devId = data.device_id || null;
      const cName = data.counter_name || 'Counter 1';
      await login(user, token, data.refresh || null, pStore, devId, data.session_expires_at || null);
      await setPairedMeta(pStore, devId, {
        terminal_id: data.terminal_id || 'POS-001',
        session_id: data.session_id || '',
        cashier_name: data.cashier_name || user.name || '',
        counter_name: cName,
      });
      setCounterName(cName);
      if (Array.isArray(pStore?.counters) && pStore.counters.length > 0) {
        setCounters(pStore.counters);
      }
    } catch (err) {
      const msg =
        err.response?.data?.error ||
        err.response?.data?.detail ||
        err.message ||
        'Could not pair with POS PC. Check email, 6-digit code & Server URL.';
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    getActiveApiUrl().then((url) => {
      setActiveUrl(url);
      setServerUrlInput(url);
    });
  }, []);

  const handleOpenServerModal = async () => {
    const current = await getActiveApiUrl();
    setActiveUrl(current);
    setServerUrlInput(current);
    setTestResult(null);
    setShowServerModal(true);
  };

  const handleTestConnection = async () => {
    if (!serverUrlInput.trim()) return;
    setTestingConnection(true);
    setTestResult(null);
    try {
      const ok = await testApiConnection(serverUrlInput.trim());
      setTestResult(
        ok
          ? { success: true, msg: 'Connected to store server.' }
          : { success: false, msg: 'Server responded with an error status.' }
      );
    } catch (err) {
      setTestResult({ success: false, msg: err.message || 'Could not reach server.' });
    } finally {
      setTestingConnection(false);
    }
  };

  const handleSaveServerUrl = async () => {
    try {
      const saved = await updateApiUrl(serverUrlInput.trim());
      setActiveUrl(saved);
      setShowServerModal(false);
      setError('');
    } catch {
      setTestResult({ success: false, msg: 'Failed to save server URL.' });
    }
  };

  const handleResetServerUrl = async () => {
    const reset = await updateApiUrl('');
    setActiveUrl(reset);
    setServerUrlInput(reset);
    setTestResult({ success: true, msg: 'Reset to default server URL.' });
  };

  const handleSendOtp = async () => {
    const digits = phone.replace(/\D+/g, '').slice(-10);
    if (digits.length !== 10) {
      setError('Enter your registered 10-digit mobile number.');
      return;
    }
    setLoading(true);
    setError('');
    try {
      await api.auth.login(digits);
      setPhone(digits);
      setOtp('');
      setStep(2);
    } catch (err) {
      const msg =
        err.response?.data?.error ||
        err.response?.data?.detail ||
        err.message ||
        'Could not send OTP. Check mobile number & server URL.';
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  const handleVerifyOtp = async (customOtp) => {
    const code = String(typeof customOtp === 'string' ? customOtp : otp).replace(/\D+/g, '');
    if (code.length < 4) {
      setError('Enter the 4-digit OTP (1234 in dev mode).');
      return;
    }
    setLoading(true);
    setError('');
    try {
      const data = await api.auth.verify(phone.replace(/\D+/g, '').slice(-10), code);
      const token = data?.token || data?.access;
      const user = data?.user;
      if (!token || !user) {
        setError('Unexpected response from server.');
        return;
      }
      if (!isUserAllowedStoreApp(user)) {
        const role = (user.role || '').toUpperCase();
        setError(
          WEB_ONLY_ROLES.includes(role)
            ? 'This role uses the Desktop POS software only.'
            : 'This account does not have Store App access.'
        );
        return;
      }
      await login(user, token, data?.refresh || null, null, null, data?.session_expires_at || null);
    } catch (err) {
      const msg = err.response?.data?.error || err.response?.data?.detail || err.message || 'Invalid OTP.';
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  return (
    <KeyboardAvoidingView
      behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
      style={{ flex: 1, backgroundColor: '#0F172A' }}
    >
      <ScrollView
        contentContainerStyle={{ flexGrow: 1, justifyContent: 'center', paddingHorizontal: 24, paddingVertical: 32 }}
        keyboardShouldPersistTaps="handled"
      >
        <TouchableOpacity
          onPress={handleOpenServerModal}
          activeOpacity={0.7}
          style={{
            position: 'absolute',
            top: 44,
            right: 20,
            padding: 11,
            borderRadius: 999,
            backgroundColor: '#1E293B',
            borderWidth: 1,
            borderColor: '#334155',
          }}
        >
          <Server size={18} color="#4ADE80" />
        </TouchableOpacity>

        <View style={{ alignItems: 'center', marginBottom: 32 }}>
          <View
            style={{
              width: 72,
              height: 72,
              borderRadius: 20,
              backgroundColor: '#1E293B',
              borderWidth: 1,
              borderColor: '#1E4D31',
              alignItems: 'center',
              justifyContent: 'center',
              marginBottom: 14,
            }}
          >
            <Package size={36} color="#4ADE80" />
          </View>
          <Text style={{ fontSize: 28, fontWeight: '900', color: '#F1F5F9', letterSpacing: 1 }}>
            EXI<Text style={{ color: '#4ADE80' }}>DASH</Text>
          </Text>
          <Text style={{ fontSize: 11, fontWeight: '700', color: '#64748B', letterSpacing: 2, marginTop: 4 }}>
            STORE COMPANION APP
          </Text>
        </View>

        <View
          style={{
            backgroundColor: '#1E293B',
            borderRadius: 16,
            padding: 20,
            borderWidth: 1,
            borderColor: '#334155',
          }}
        >
          {/* Mode Switcher: POS Counter Pairing (Zero SMS) vs Mobile OTP */}
          <View
            style={{
              flexDirection: 'row',
              backgroundColor: '#162033',
              borderRadius: 10,
              padding: 3,
              marginBottom: 16,
              borderWidth: 1,
              borderColor: '#334155',
            }}
          >
            <TouchableOpacity
              onPress={() => { setLoginMode('PAIR'); setError(''); }}
              style={{
                flex: 1,
                flexDirection: 'row',
                alignItems: 'center',
                justifyContent: 'center',
                paddingVertical: 9,
                borderRadius: 8,
                backgroundColor: loginMode === 'PAIR' ? '#16A34A' : 'transparent',
                gap: 6,
              }}
            >
              <QrCode size={14} color={loginMode === 'PAIR' ? '#FFFFFF' : '#94A3B8'} />
              <Text style={{ color: loginMode === 'PAIR' ? '#FFFFFF' : '#94A3B8', fontSize: 12, fontWeight: '800' }}>
                POS PC Code
              </Text>
            </TouchableOpacity>
            <TouchableOpacity
              onPress={() => { setLoginMode('PHONE'); setError(''); }}
              style={{
                flex: 1,
                flexDirection: 'row',
                alignItems: 'center',
                justifyContent: 'center',
                paddingVertical: 9,
                borderRadius: 8,
                backgroundColor: loginMode === 'PHONE' ? '#16A34A' : 'transparent',
                gap: 6,
              }}
            >
              <Phone size={14} color={loginMode === 'PHONE' ? '#FFFFFF' : '#94A3B8'} />
              <Text style={{ color: loginMode === 'PHONE' ? '#FFFFFF' : '#94A3B8', fontSize: 12, fontWeight: '800' }}>
                Mobile OTP
              </Text>
            </TouchableOpacity>
          </View>

          <Text style={{ fontSize: 19, fontWeight: '800', color: '#F8FAFC', marginBottom: 6 }}>
            {loginMode === 'PAIR'
              ? 'Pair with POS Counter'
              : step === 1
                ? 'Staff Mobile Login'
                : 'Enter 4-Digit OTP'}
          </Text>
          <Text style={{ fontSize: 12.5, color: '#94A3B8', marginBottom: 18, lineHeight: 18 }}>
            {loginMode === 'PAIR'
              ? 'Open Scanner tray (or Settings → Hardware) on your store POS PC and enter your email + 6-digit pairing code.'
              : step === 1
                ? 'Enter the mobile number added in Team & Roles on your store PC.'
                : `OTP sent to +91 ${phone}.`}
          </Text>

          {error ? (
            <View
              style={{
                backgroundColor: '#2B1418',
                borderWidth: 1,
                borderColor: '#DC2626',
                borderRadius: 10,
                padding: 10,
                marginBottom: 14,
              }}
            >
              <Text style={{ color: '#FCA5A5', fontSize: 12.5, fontWeight: '600' }}>{error}</Text>
            </View>
          ) : null}

          {loginMode === 'PAIR' ? (
            <>
              <View
                style={{
                  backgroundColor: '#162033',
                  borderWidth: 1,
                  borderColor: '#334155',
                  borderRadius: 10,
                  flexDirection: 'row',
                  alignItems: 'center',
                  paddingHorizontal: 12,
                  marginBottom: 12,
                }}
              >
                <Mail size={16} color="#64748B" />
                <TextInput
                  value={pairEmail}
                  onChangeText={setPairEmail}
                  placeholder="staff@yourstore.com"
                  placeholderTextColor="#475569"
                  autoCapitalize="none"
                  autoCorrect={false}
                  keyboardType="email-address"
                  style={{ flex: 1, color: '#F8FAFC', fontSize: 15, fontWeight: '600', paddingVertical: 12, marginLeft: 10 }}
                />
              </View>
              <View
                style={{
                  backgroundColor: '#162033',
                  borderWidth: 1,
                  borderColor: '#334155',
                  borderRadius: 10,
                  flexDirection: 'row',
                  alignItems: 'center',
                  paddingHorizontal: 12,
                  marginBottom: 18,
                }}
              >
                <KeyRound size={16} color="#64748B" />
                <TextInput
                  value={pairOtp}
                  onChangeText={(t) => setPairOtp(t.replace(/\D+/g, '').slice(0, 6))}
                  placeholder="6-digit code from POS PC"
                  placeholderTextColor="#475569"
                  keyboardType="number-pad"
                  maxLength={6}
                  style={{ flex: 1, color: '#4ADE80', fontSize: 19, fontWeight: '800', letterSpacing: 6, paddingVertical: 12, marginLeft: 10 }}
                />
              </View>
              <TouchableOpacity
                onPress={handlePairLogin}
                disabled={loading}
                activeOpacity={0.85}
                style={{
                  backgroundColor: loading ? '#14532D' : '#16A34A',
                  borderRadius: 10,
                  paddingVertical: 14,
                  alignItems: 'center',
                }}
              >
                {loading ? (
                  <ActivityIndicator color="#FFFFFF" />
                ) : (
                  <Text style={{ color: '#FFFFFF', fontSize: 15, fontWeight: '800' }}>Connect & Sign In</Text>
                )}
              </TouchableOpacity>
            </>
          ) : step === 1 ? (
            <>
              <View
                style={{
                  backgroundColor: '#162033',
                  borderWidth: 1,
                  borderColor: '#334155',
                  borderRadius: 10,
                  flexDirection: 'row',
                  alignItems: 'center',
                  paddingHorizontal: 12,
                  marginBottom: 18,
                }}
              >
                <Phone size={16} color="#64748B" />
                <Text style={{ color: '#94A3B8', fontSize: 16, fontWeight: '700', marginLeft: 8 }}>+91</Text>
                <TextInput
                  value={phone}
                  onChangeText={setPhone}
                  placeholder="9876543210"
                  placeholderTextColor="#475569"
                  keyboardType="phone-pad"
                  maxLength={10}
                  style={{ flex: 1, color: '#F8FAFC', fontSize: 17, fontWeight: '700', paddingVertical: 12, marginLeft: 8 }}
                />
              </View>
              <TouchableOpacity
                onPress={handleSendOtp}
                disabled={loading}
                activeOpacity={0.85}
                style={{
                  backgroundColor: loading ? '#14532D' : '#16A34A',
                  borderRadius: 10,
                  paddingVertical: 14,
                  alignItems: 'center',
                }}
              >
                {loading ? (
                  <ActivityIndicator color="#FFFFFF" />
                ) : (
                  <Text style={{ color: '#FFFFFF', fontSize: 15, fontWeight: '800' }}>Send OTP</Text>
                )}
              </TouchableOpacity>
            </>
          ) : (
            <>
              <OtpBoxInput
                length={4}
                value={otp}
                autoFocus={true}
                onChange={(val) => setOtp(val)}
                onComplete={(val) => {
                  setOtp(val);
                  handleVerifyOtp(val);
                }}
              />
              <TouchableOpacity
                onPress={() => handleVerifyOtp()}
                disabled={loading}
                activeOpacity={0.85}
                style={{
                  backgroundColor: loading ? '#14532D' : '#16A34A',
                  borderRadius: 10,
                  paddingVertical: 14,
                  alignItems: 'center',
                  marginBottom: 10,
                }}
              >
                {loading ? (
                  <ActivityIndicator color="#FFFFFF" />
                ) : (
                  <Text style={{ color: '#FFFFFF', fontSize: 15, fontWeight: '800' }}>Verify & Sign In</Text>
                )}
              </TouchableOpacity>
              <TouchableOpacity onPress={() => { setStep(1); setError(''); }} style={{ alignItems: 'center', paddingVertical: 6 }}>
                <Text style={{ color: '#94A3B8', fontSize: 12.5, fontWeight: '600' }}>Change Mobile Number</Text>
              </TouchableOpacity>
            </>
          )}
        </View>

        <Text style={{ textAlign: 'center', color: '#475569', fontSize: 11, marginTop: 18 }}>
          Server: {activeUrl || 'Not configured'}
        </Text>
      </ScrollView>

      <Modal visible={showServerModal} transparent animationType="fade" onRequestClose={() => setShowServerModal(false)}>
        <View style={{ flex: 1, backgroundColor: 'rgba(0,0,0,0.72)', justifyContent: 'center', padding: 20 }}>
          <View style={{ backgroundColor: '#1E293B', borderRadius: 16, padding: 20, borderWidth: 1, borderColor: '#334155' }}>
            <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <Text style={{ color: '#F1F5F9', fontSize: 17, fontWeight: '800' }}>Server Address</Text>
              <TouchableOpacity onPress={() => setShowServerModal(false)}>
                <X size={20} color="#94A3B8" />
              </TouchableOpacity>
            </View>
            <TextInput
              value={serverUrlInput}
              onChangeText={setServerUrlInput}
              placeholder="http://192.168.1.10:8010/api"
              placeholderTextColor="#475569"
              autoCapitalize="none"
              autoCorrect={false}
              style={{
                backgroundColor: '#162033',
                borderWidth: 1,
                borderColor: '#334155',
                borderRadius: 10,
                padding: 12,
                color: '#F1F5F9',
                fontSize: 13.5,
                marginBottom: 12,
              }}
            />
            {testResult && (
              <View style={{ flexDirection: 'row', alignItems: 'center', marginBottom: 12 }}>
                {testResult.success ? <CheckCircle2 size={16} color="#4ADE80" /> : <XCircle size={16} color="#F87171" />}
                <Text style={{ marginLeft: 6, fontSize: 12, color: testResult.success ? '#86EFAC' : '#FCA5A5' }}>
                  {testResult.msg}
                </Text>
              </View>
            )}
            <View style={{ flexDirection: 'row', gap: 8 }}>
              <TouchableOpacity
                onPress={handleTestConnection}
                disabled={testingConnection}
                style={{ flex: 1, backgroundColor: '#273549', borderRadius: 9, paddingVertical: 11, alignItems: 'center', flexDirection: 'row', justifyContent: 'center' }}
              >
                <RefreshCw size={14} color="#E2E8F0" />
                <Text style={{ color: '#E2E8F0', fontWeight: '700', fontSize: 12.5, marginLeft: 5 }}>Test</Text>
              </TouchableOpacity>
              <TouchableOpacity
                onPress={handleResetServerUrl}
                style={{ flex: 1, backgroundColor: '#273549', borderRadius: 9, paddingVertical: 11, alignItems: 'center' }}
              >
                <Text style={{ color: '#94A3B8', fontWeight: '700', fontSize: 12.5 }}>Reset</Text>
              </TouchableOpacity>
              <TouchableOpacity
                onPress={handleSaveServerUrl}
                style={{ flex: 1.2, backgroundColor: '#16A34A', borderRadius: 9, paddingVertical: 11, alignItems: 'center' }}
              >
                <Text style={{ color: '#FFFFFF', fontWeight: '800', fontSize: 12.5 }}>Save</Text>
              </TouchableOpacity>
            </View>
          </View>
        </View>
      </Modal>
    </KeyboardAvoidingView>
  );
}
