import React, { useState, useEffect } from 'react';
import { View, Text, TextInput, TouchableOpacity, ActivityIndicator, Modal } from 'react-native';
import { api, getActiveApiUrl, updateApiUrl, testApiConnection, DEFAULT_API_URL } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { isUserAllowedStoreApp, WEB_ONLY_ROLES } from '../config/rbac';
import { Package, Settings, Server, CheckCircle2, XCircle, RefreshCw, X } from 'lucide-react-native';
import OtpBoxInput from '../components/OtpBoxInput';

export default function LoginPage() {
  const [phone, setPhone] = useState('');
  const [otp, setOtp] = useState('');
  const [step, setStep] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  // Server Settings Modal State
  const [showServerModal, setShowServerModal] = useState(false);
  const [serverUrlInput, setServerUrlInput] = useState('');
  const [activeUrl, setActiveUrl] = useState('');
  const [testingConnection, setTestingConnection] = useState(false);
  const [testResult, setTestResult] = useState(null); // { success: boolean, msg: string }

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
      if (ok) {
        setTestResult({ success: true, msg: 'Backend reached successfully!' });
      } else {
        setTestResult({ success: false, msg: 'Backend responded with error status.' });
      }
    } catch (err) {
      setTestResult({ success: false, msg: err.message || 'Could not connect to backend.' });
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
    } catch (err) {
      setTestResult({ success: false, msg: 'Failed to save URL' });
    }
  };

  const handleResetServerUrl = async () => {
    const reset = await updateApiUrl('');
    setActiveUrl(reset);
    setServerUrlInput(reset);
    setTestResult({ success: true, msg: 'Reset to default URL' });
  };

  const login = useAuthStore(state => state.login);

  const handleRequestOTP = async () => {
    if (phone.length < 10) {
      setError('Please enter a valid 10-digit number');
      return;
    }
    setLoading(true);
    setError('');
    try {
      await api.auth.login(phone);
      setStep(2);
    } catch (err) {
      const msg = err.response?.data?.error || err.response?.data?.detail || err.message || 'Failed to send OTP';
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  const handleVerifyOTP = async (customOtp) => {
    const code = typeof customOtp === 'string' ? customOtp : otp;
    if (code.length < 4) {
      setError('Please enter valid OTP');
      return;
    }
    setLoading(true);
    setError('');
    try {
      const data = await api.auth.verify(phone, code);
      const token = data?.token || data?.access;
      const user = data?.user;
      if (token && user) {
        const isAllowed = isUserAllowedStoreApp(user);
        if (!isAllowed) {
          const role = (user.role || '').toUpperCase();
          if (WEB_ONLY_ROLES.includes(role)) {
            setError('Web-Only Role: Accountants and Catalog Managers sign in via the Admin Web Portal.');
          } else {
            setError('Access Denied: Store App is restricted to authorized store staff and cashiers.');
          }
          return;
        }
        await login(user, token, data?.refresh || null);
      }
    } catch (err) {
      const msg = err.response?.data?.error || err.response?.data?.detail || err.message || 'Invalid OTP';
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  return (
    <View className="flex-1 bg-scanner-bg justify-center px-6 relative">
      {/* Top Bar Server Settings Button */}
      <TouchableOpacity 
        className="absolute top-12 right-6 p-3 rounded-full bg-scanner-card border border-gray-800 flex-row items-center space-x-1"
        onPress={handleOpenServerModal}
        activeOpacity={0.7}
      >
        <Server size={18} color="#00E676" />
      </TouchableOpacity>

      <View className="items-center mb-10">
        <View className="w-20 h-20 rounded-full bg-scanner-card items-center justify-center mb-4 border border-scanner-accent/20 shadow-[0_0_15px_rgba(0,230,118,0.2)]">
          <Package size={40} color="#00E676" />
        </View>
        <Text className="text-3xl font-black text-white tracking-wider">EXI<Text className="text-scanner-accent">DASH</Text></Text>
        <Text className="text-gray-400 font-medium tracking-widest text-xs mt-1">OPERATIONS HUB</Text>
      </View>

      <View className="bg-scanner-card p-6 rounded-2xl border border-gray-800">
        <Text className="text-xl font-bold text-white mb-6">
          {step === 1 ? 'Store Access' : 'Verify OTP'}
        </Text>

        {error ? <Text className="text-scanner-danger mb-4 text-sm">{error}</Text> : null}

        {step === 1 ? (
          <>
            <View className="bg-black border border-gray-800 rounded-xl flex-row items-center px-4 py-3 mb-6">
              <Text className="text-gray-400 text-lg mr-2">+91</Text>
              <TextInput
                className="flex-1 text-white text-lg font-medium"
                placeholder="Staff Mobile Number"
                placeholderTextColor="#666"
                keyboardType="phone-pad"
                maxLength={10}
                value={phone}
                onChangeText={setPhone}
              />
            </View>
            <TouchableOpacity 
              className="bg-scanner-accent py-4 rounded-xl items-center"
              onPress={handleRequestOTP}
              disabled={loading}
            >
              {loading ? <ActivityIndicator color="#000" /> : <Text className="text-black font-bold text-lg">Send OTP</Text>}
            </TouchableOpacity>
          </>
        ) : (
          <>
            <OtpBoxInput
              length={4}
              value={otp}
              onChange={setOtp}
              onComplete={(completedCode) => handleVerifyOTP(completedCode)}
              autoFocus={true}
              theme="dark"
              accentColor="#00E676"
            />
            <TouchableOpacity 
              className="bg-scanner-accent py-4 rounded-xl items-center"
              onPress={() => handleVerifyOTP()}
              disabled={loading || otp.length < 4}
            >
              {loading ? <ActivityIndicator color="#000" /> : <Text className="text-black font-bold text-lg">Verify & Login</Text>}
            </TouchableOpacity>
            
            <TouchableOpacity className="mt-6 items-center" onPress={() => { setStep(1); setOtp(''); }}>
              <Text className="text-gray-400">Change Mobile Number</Text>
            </TouchableOpacity>
          </>
        )}
      </View>

      {/* Active Server Pill at bottom */}
      <TouchableOpacity 
        onPress={handleOpenServerModal}
        className="mt-6 flex-row items-center justify-center space-x-2 py-2"
      >
        <View className="w-2 h-2 rounded-full bg-scanner-accent" />
        <Text className="text-xs text-gray-400">
          Server: <Text className="text-gray-300 font-mono">{activeUrl.replace(/^https?:\/\//, '').replace(/\/api$/, '')}</Text>
        </Text>
      </TouchableOpacity>

      {/* Server Configuration Modal */}
      <Modal
        visible={showServerModal}
        transparent={true}
        animationType="slide"
        onRequestClose={() => setShowServerModal(false)}
      >
        <View className="flex-1 bg-black/80 justify-end">
          <View className="bg-scanner-card border-t border-gray-800 p-6 rounded-t-3xl">
            <View className="flex-row items-center justify-between mb-4">
              <View className="flex-row items-center space-x-2">
                <Server size={22} color="#00E676" />
                <Text className="text-xl font-bold text-white">Server Connection</Text>
              </View>
              <TouchableOpacity 
                onPress={() => setShowServerModal(false)}
                className="p-1 rounded-full bg-gray-800"
              >
                <X size={20} color="#fff" />
              </TouchableOpacity>
            </View>

            <Text className="text-gray-400 text-xs mb-4">
              Enter your laptop local IP (e.g. http://192.168.1.10:8000/api) or Cloudflare Tunnel URL to test and manage locally without live deployment.
            </Text>

            <View className="bg-black border border-gray-800 rounded-xl px-4 py-3 mb-3">
              <Text className="text-gray-500 text-xs mb-1 font-semibold">BACKEND API URL</Text>
              <TextInput
                className="text-white text-base font-mono"
                placeholder="http://192.168.1.5:8000/api"
                placeholderTextColor="#666"
                autoCapitalize="none"
                autoCorrect={false}
                value={serverUrlInput}
                onChangeText={setServerUrlInput}
              />
            </View>

            {testResult && (
              <View className={`p-3 rounded-xl mb-4 flex-row items-center space-x-2 ${testResult.success ? 'bg-emerald-950/60 border border-emerald-500/40' : 'bg-red-950/60 border border-red-500/40'}`}>
                {testResult.success ? (
                  <CheckCircle2 size={18} color="#10B981" />
                ) : (
                  <XCircle size={18} color="#EF4444" />
                )}
                <Text className={`text-xs flex-1 ${testResult.success ? 'text-emerald-300' : 'text-red-300'}`}>
                  {testResult.msg}
                </Text>
              </View>
            )}

            <View className="flex-row space-x-3 mb-3">
              <TouchableOpacity
                className="flex-1 bg-gray-800 py-3 rounded-xl items-center flex-row justify-center space-x-2"
                onPress={handleTestConnection}
                disabled={testingConnection}
              >
                {testingConnection ? (
                  <ActivityIndicator size="small" color="#00E676" />
                ) : (
                  <>
                    <RefreshCw size={16} color="#00E676" />
                    <Text className="text-white font-semibold text-sm">Test Ping</Text>
                  </>
                )}
              </TouchableOpacity>

              <TouchableOpacity
                className="flex-1 bg-scanner-accent py-3 rounded-xl items-center justify-center"
                onPress={handleSaveServerUrl}
              >
                <Text className="text-black font-bold text-sm">Save & Apply</Text>
              </TouchableOpacity>
            </View>

            <TouchableOpacity
              className="py-2 items-center"
              onPress={handleResetServerUrl}
            >
              <Text className="text-gray-500 text-xs">Reset to Default ({DEFAULT_API_URL})</Text>
            </TouchableOpacity>
          </View>
        </View>
      </Modal>
    </View>
  );
}
