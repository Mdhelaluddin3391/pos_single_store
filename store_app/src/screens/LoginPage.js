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
  storeApi,
  getActiveApiUrl,
  updateApiUrl,
  testApiConnection,
} from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useSettingsStore } from '../store/useSettingsStore';
import { isUserAllowedStoreApp, WEB_ONLY_ROLES } from '../config/rbac';
import { Package, Server, CheckCircle2, XCircle, RefreshCw, X, Mail, KeyRound } from 'lucide-react-native';
import OtpBoxInput from '../components/OtpBoxInput';

export default function LoginPage() {
  const [email, setEmail] = useState('');
  const [otp, setOtp] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  // Server URL Settings Modal
  const [showServerModal, setShowServerModal] = useState(false);
  const [serverUrlInput, setServerUrlInput] = useState('');
  const [activeUrl, setActiveUrl] = useState('');
  const [testingConnection, setTestingConnection] = useState(false);
  const [testResult, setTestResult] = useState(null);

  const login = useAuthStore((state) => state.login);
  const setCounterName = useSettingsStore((state) => state.setCounterName);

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

  const handlePairLogin = async (customOtp) => {
    const cleanEmail = email.trim().toLowerCase();
    const cleanOtp = String(typeof customOtp === 'string' ? customOtp : otp).replace(/\D+/g, '');

    if (!cleanEmail || !cleanEmail.includes('@')) {
      setError('Enter your registered employee email from Team & Roles.');
      return;
    }
    if (cleanOtp.length !== 6) {
      setError('Enter the 6-digit pairing OTP shown on your POS PC.');
      return;
    }

    setLoading(true);
    setError('');
    try {
      const res = await storeApi.post('/auth/store-app/pair-login/', {
        email: cleanEmail,
        otp: cleanOtp,
        device_name: `${Platform.OS === 'ios' ? 'iPhone' : 'Android'} Store App`,
      });
      const data = res?.data || {};
      const token = data.token || data.access;
      const user = data.user;

      if (!token || !user) {
        setError('Unexpected response from server.');
        return;
      }

      if (!isUserAllowedStoreApp(user)) {
        const role = (user.role || '').toUpperCase();
        setError(
          WEB_ONLY_ROLES.includes(role)
            ? 'This role uses the Desktop POS software only.'
            : 'This account does not have Store App permission.'
        );
        return;
      }

      // Lock paired counter automatically (updates Scanner + Dynamic UPI QR Display!)
      const pairedCounter = data.counter_name || 'Counter 1';
      await setCounterName(pairedCounter);
      await login(user, token, data.refresh || null, data.store || null, data.device_id || null);
    } catch (err) {
      const msg =
        err.response?.data?.error ||
        err.response?.data?.detail ||
        err.message ||
        'Pairing failed. Generate a new 6-digit code on your POS PC.';
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  return (
    <KeyboardAvoidingView
      behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
      style={{ flex: 1, backgroundColor: '#0E1116' }}
    >
      <ScrollView
        contentContainerStyle={{ flexGrow: 1, justifyContent: 'center', paddingHorizontal: 24, paddingVertical: 32 }}
        keyboardShouldPersistTaps="handled"
      >
        {/* Server URL Config Button */}
        <TouchableOpacity
          onPress={handleOpenServerModal}
          activeOpacity={0.7}
          style={{
            position: 'absolute',
            top: 44,
            right: 20,
            padding: 11,
            borderRadius: 999,
            backgroundColor: '#151921',
            borderWidth: 1,
            borderColor: '#232936',
          }}
        >
          <Server size={18} color="#4ADE80" />
        </TouchableOpacity>

        {/* Brand */}
        <View style={{ alignItems: 'center', marginBottom: 32 }}>
          <View
            style={{
              width: 72,
              height: 72,
              borderRadius: 20,
              backgroundColor: '#151921',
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

        {/* Pairing Form Card */}
        <View
          style={{
            backgroundColor: '#151921',
            borderRadius: 16,
            padding: 20,
            borderWidth: 1,
            borderColor: '#232936',
          }}
        >
          <Text style={{ fontSize: 19, fontWeight: '800', color: '#F8FAFC', marginBottom: 6 }}>
            Pair with Store POS
          </Text>
          <Text style={{ fontSize: 12.5, color: '#94A3B8', marginBottom: 18, lineHeight: 18 }}>
            Enter your employee email and the 6-digit single-use OTP shown in your desktop POS software (Pair Phone).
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

          <Text style={{ fontSize: 11.5, fontWeight: '700', color: '#94A3B8', marginBottom: 6 }}>
            Employee Email
          </Text>
          <View
            style={{
              backgroundColor: '#0C0F14',
              borderWidth: 1,
              borderColor: '#232936',
              borderRadius: 10,
              flexDirection: 'row',
              alignItems: 'center',
              paddingHorizontal: 12,
              marginBottom: 16,
            }}
          >
            <Mail size={17} color="#64748B" />
            <TextInput
              value={email}
              onChangeText={setEmail}
              placeholder="cashier@yourstore.com"
              placeholderTextColor="#475569"
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="email-address"
              style={{ flex: 1, color: '#F8FAFC', fontSize: 15, paddingVertical: 12, marginLeft: 8 }}
            />
          </View>

          <View style={{ flexDirection: 'row', alignItems: 'center', marginBottom: 8 }}>
            <KeyRound size={14} color="#94A3B8" />
            <Text style={{ fontSize: 11.5, fontWeight: '700', color: '#94A3B8', marginLeft: 6 }}>
              6-Digit Store Pairing OTP
            </Text>
          </View>

          <OtpBoxInput
            length={6}
            value={otp}
            autoFocus={false}
            onChange={(val) => setOtp(val)}
            onComplete={(val) => {
              setOtp(val);
              if (email.trim().includes('@')) {
                handlePairLogin(val);
              }
            }}
          />

          <TouchableOpacity
            onPress={() => handlePairLogin()}
            disabled={loading}
            activeOpacity={0.85}
            style={{
              backgroundColor: loading ? '#14532D' : '#16A34A',
              borderRadius: 10,
              paddingVertical: 14,
              alignItems: 'center',
              marginTop: 20,
            }}
          >
            {loading ? (
              <ActivityIndicator color="#FFFFFF" />
            ) : (
              <Text style={{ color: '#FFFFFF', fontSize: 15, fontWeight: '800' }}>
                Pair & Sign In
              </Text>
            )}
          </TouchableOpacity>
        </View>

        <Text style={{ textAlign: 'center', color: '#475569', fontSize: 11, marginTop: 18 }}>
          Server: {activeUrl || 'Not configured'}
        </Text>
      </ScrollView>

      {/* Server Settings Modal */}
      <Modal visible={showServerModal} transparent animationType="fade" onRequestClose={() => setShowServerModal(false)}>
        <View style={{ flex: 1, backgroundColor: 'rgba(0,0,0,0.72)', justifyContent: 'center', padding: 20 }}>
          <View style={{ backgroundColor: '#151921', borderRadius: 16, padding: 20, borderWidth: 1, borderColor: '#232936' }}>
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
                backgroundColor: '#0C0F14',
                borderWidth: 1,
                borderColor: '#232936',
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
                style={{ flex: 1, backgroundColor: '#1C222D', borderRadius: 9, paddingVertical: 11, alignItems: 'center', flexDirection: 'row', justifyContent: 'center' }}
              >
                <RefreshCw size={14} color="#E2E8F0" />
                <Text style={{ color: '#E2E8F0', fontWeight: '700', fontSize: 12.5, marginLeft: 5 }}>Test</Text>
              </TouchableOpacity>
              <TouchableOpacity
                onPress={handleResetServerUrl}
                style={{ flex: 1, backgroundColor: '#1C222D', borderRadius: 9, paddingVertical: 11, alignItems: 'center' }}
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
