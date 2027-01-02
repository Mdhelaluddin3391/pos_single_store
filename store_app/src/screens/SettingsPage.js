import React, { useState, useEffect } from 'react';
import { View, Text, TouchableOpacity, Switch, TextInput, ActivityIndicator, Alert, ScrollView } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Settings, ArrowLeft, ScanBarcode, Camera, Flashlight, Server, CheckCircle2, XCircle, RefreshCw, LogOut, User, Volume2, Sparkles } from 'lucide-react-native';
import { useSettingsStore } from '../store/useSettingsStore';
import { useAuthStore } from '../store/useAuthStore';
import { api, getActiveApiUrl, updateApiUrl, testApiConnection, DEFAULT_API_URL, invalidateCache } from '../api/client';
import { resolveStoreAppAccess } from '../config/rbac';
import { useToastStore } from '../store/useToastStore';
import { playScanBeep } from '../utils/soundService';
import Constants from 'expo-constants';

export default function SettingsPage({ navigation }) {
  const { 
    scannerMode, 
    setScannerMode, 
    scanMethod, 
    setScanMethod, 
    isFlashlightEnabled, 
    toggleFlashlight, 
    isBeepEnabled, 
    toggleBeep,
    counterName,
    setCounterName,
    counters: availableCounters,
  } = useSettingsStore();
  const logout = useAuthStore((state) => state.logout);
  const user = useAuthStore((state) => state.user);
  const pairedStore = useAuthStore((state) => state.pairedStore);
  const deviceId = useAuthStore((state) => state.deviceId);
  const isPaired = Boolean(deviceId);
  const canSwitchCounter = resolveStoreAppAccess(user).canSwitchCounter;
  const storesList = Array.isArray(user?.registered_stores_details) ? user.registered_stores_details : [];
  const activeStoreObj = storesList.find((w) => Number(w.id) === Number(user?.store)) || storesList[0] || null;
  const countersList = Array.isArray(availableCounters) && availableCounters.length > 0 ? availableCounters : ['Counter 1'];

  const [activeUrl, setActiveUrl] = useState('');
  const [urlInput, setUrlInput] = useState('');
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [saving, setSaving] = useState(false);

  const handleLogoutPress = () => {
    Alert.alert(
      'Log Out',
      'Are you sure you want to log out of FinovaPOS Store on this device?',
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Log Out',
          style: 'destructive',
          onPress: async () => {
            invalidateCache();
            await logout();
          },
        },
      ],
      { cancelable: true }
    );
  };

  useEffect(() => {
    getActiveApiUrl().then((url) => {
      setActiveUrl(url);
      setUrlInput(url);
    });
  }, []);

  const handleTestConnection = async () => {
    if (!urlInput.trim()) return;
    setTesting(true);
    setTestResult(null);
    try {
      const ok = await testApiConnection(urlInput.trim());
      if (ok) {
        setTestResult({ success: true, msg: 'Connected successfully to backend!' });
      } else {
        setTestResult({ success: false, msg: 'Server responded with error status.' });
      }
    } catch (err) {
      setTestResult({ success: false, msg: err.message || 'Cannot reach backend server.' });
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const saved = await updateApiUrl(urlInput.trim());
      setActiveUrl(saved);
      setTestResult({ success: true, msg: 'Saved successfully!' });
    } catch {
      setTestResult({ success: false, msg: 'Failed to save URL' });
    } finally {
      setSaving(false);
    }
  };

  const handleReset = async () => {
    const def = await updateApiUrl('');
    setActiveUrl(def);
    setUrlInput(def);
    setTestResult({ success: true, msg: 'Reset to default URL' });
  };

  return (
    <SafeAreaView className="flex-1 bg-scanner-bg">
      <View className="bg-scanner-card border-b border-gray-800 p-4 flex-row items-center gap-3">
        <TouchableOpacity onPress={() => navigation.goBack()} className="p-1">
          <ArrowLeft size={24} color="#FFF" />
        </TouchableOpacity>
        <View className="flex-row items-center gap-2">
          <Settings size={20} color="#4ADE80" />
          <Text className="text-xl font-bold text-scanner-accent">App Settings</Text>
        </View>
      </View>

      <ScrollView className="flex-1 p-4" showsVerticalScrollIndicator={false}>
        {/* Mobile Scanner & Active POS Counter Pairing */}
        <Text className="text-lg font-bold mb-2 text-gray-300">POS Counter Connection</Text>
        <View className={`p-4 rounded-xl border mb-6 ${isPaired ? 'border-emerald-500/40 bg-emerald-950/30' : 'border-amber-500/40 bg-amber-950/20'}`}>
          <Text className="text-white font-bold text-base mb-1">
            {isPaired ? `Connected to ${counterName || 'Counter 1'}` : 'Not Connected to a POS Counter'}
          </Text>
          <Text className="text-gray-400 text-xs mb-3">
            {isPaired
              ? 'Wireless barcode scans and live customer UPI QR display sync directly with this billing counter.'
              : 'Open Scanner tray (or Settings → Hardware) on your POS PC and scan the Pairing QR here.'}
          </Text>
          {countersList.length > 1 && canSwitchCounter && (
            <View className="mb-3">
              <Text className="text-[11px] font-bold text-gray-400 uppercase mb-2">Active Counter (1–5)</Text>
              <View className="flex-row flex-wrap gap-2">
                {countersList.map((cname) => {
                  const active = cname === (counterName || 'Counter 1');
                  return (
                    <TouchableOpacity
                      key={cname}
                      onPress={() => {
                        setCounterName(cname);
                        useToastStore.getState().showToast(`Switched active counter to ${cname}`, 'success');
                      }}
                      className={`px-3 py-1.5 rounded-lg border ${active ? 'bg-emerald-600 border-emerald-400' : 'bg-black/40 border-gray-700'}`}
                    >
                      <Text className={`text-xs font-bold ${active ? 'text-white' : 'text-gray-300'}`}>{cname}</Text>
                    </TouchableOpacity>
                  );
                })}
              </View>
            </View>
          )}
          {countersList.length > 1 && !canSwitchCounter && (
            <View className="mb-3 px-3 py-2 rounded-lg bg-black/30 border border-gray-700">
              <Text className="text-[11px] text-gray-400">
                Locked to <Text className="text-white font-bold">{counterName || 'Counter 1'}</Text> — scan a new Counter QR or ask a Manager to switch counters.
              </Text>
            </View>
          )}
          <View className="flex-row gap-2">
            <TouchableOpacity
              onPress={() => navigation.navigate('PosScanner', { pairMode: true })}
              className="flex-1 bg-emerald-600 py-3 rounded-xl items-center"
            >
              <Text className="text-white font-bold text-sm">
                {isPaired ? 'Re-scan Counter QR' : 'Scan Counter QR to Connect'}
              </Text>
            </TouchableOpacity>
            {isPaired && (
              <TouchableOpacity
                onPress={() => {
                  Alert.alert(
                    'Unpair Scanner',
                    'Disconnect this phone from the POS counter?',
                    [
                      { text: 'Cancel', style: 'cancel' },
                      {
                        text: 'Unpair',
                        style: 'destructive',
                        onPress: async () => {
                          await useAuthStore.getState().clearPairing();
                          useToastStore.getState().showToast('Unpaired from POS counter', 'info');
                        },
                      },
                    ]
                  );
                }}
                className="bg-red-950/70 border border-red-500/40 px-4 py-3 rounded-xl items-center justify-center"
              >
                <Text className="text-red-300 font-bold text-sm">Unpair</Text>
              </TouchableOpacity>
            )}
          </View>
        </View>

        {/* Scanner Configuration */}
        <Text className="text-lg font-bold mb-4 text-gray-300">Scanner Configuration</Text>
        
        <View className="space-y-4 mb-6">
          {/* Laser Mode */}
          <TouchableOpacity 
            onPress={() => setScannerMode('LASER')}
            className={`flex-row p-4 rounded-xl border ${scannerMode === 'LASER' ? 'border-scanner-accent bg-scanner-accent/10' : 'border-gray-800 bg-scanner-card'}`}
          >
            <View className="mr-3 mt-1">
              <View className={`w-6 h-6 rounded-full border-2 items-center justify-center ${scannerMode === 'LASER' ? 'border-scanner-accent' : 'border-gray-500'}`}>
                {scannerMode === 'LASER' && <View className="w-3 h-3 rounded-full bg-scanner-accent" />}
              </View>
            </View>
            <View className="flex-1">
              <View className="flex-row items-center gap-2 mb-1">
                <ScanBarcode size={20} color={scannerMode === 'LASER' ? '#4ADE80' : '#666'} />
                <Text className={`font-bold text-lg ${scannerMode === 'LASER' ? 'text-white' : 'text-gray-300'}`}>Hardware Laser Scanner</Text>
              </View>
              <Text className="text-sm text-gray-400">Optimized for physical Zebra/Sunmi devices. Uses rapid keyboard input.</Text>
            </View>
          </TouchableOpacity>

          {/* Camera Mode */}
          <TouchableOpacity 
            onPress={() => setScannerMode('CAMERA')}
            className={`flex-row p-4 rounded-xl border ${scannerMode === 'CAMERA' ? 'border-scanner-accent bg-scanner-accent/10' : 'border-gray-800 bg-scanner-card'}`}
          >
            <View className="mr-3 mt-1">
              <View className={`w-6 h-6 rounded-full border-2 items-center justify-center ${scannerMode === 'CAMERA' ? 'border-scanner-accent' : 'border-gray-500'}`}>
                {scannerMode === 'CAMERA' && <View className="w-3 h-3 rounded-full bg-scanner-accent" />}
              </View>
            </View>
            <View className="flex-1">
              <View className="flex-row items-center gap-2 mb-1">
                <Camera size={20} color={scannerMode === 'CAMERA' ? '#4ADE80' : '#666'} />
                <Text className={`font-bold text-lg ${scannerMode === 'CAMERA' ? 'text-white' : 'text-gray-300'}`}>Phone Camera (Software)</Text>
              </View>
              <Text className="text-sm text-gray-400">Uses phone camera with native uncropped FOV, Auto & Button modes.</Text>
            </View>
          </TouchableOpacity>

          {/* Default Scanning Method (Auto vs Button) */}
          {scannerMode === 'CAMERA' && (
            <View className="p-4 rounded-xl border border-gray-800 bg-scanner-card space-y-3">
              <Text className="font-bold text-base text-white">Default Camera Scan Method</Text>
              <Text className="text-sm text-gray-400">Choose how the phone camera scans barcodes across the app.</Text>
              
              <View className="flex-row gap-3 mt-2">
                <TouchableOpacity 
                  onPress={() => setScanMethod('AUTO')}
                  className={`flex-1 p-3 rounded-lg border flex-row items-center justify-center gap-2 ${scanMethod === 'AUTO' ? 'border-scanner-accent bg-scanner-accent/15' : 'border-gray-700 bg-gray-900'}`}
                >
                  <Sparkles size={16} color={scanMethod === 'AUTO' ? '#4ADE80' : '#9CA3AF'} />
                  <Text className={`font-bold text-sm ${scanMethod === 'AUTO' ? 'text-scanner-accent' : 'text-gray-300'}`}>Auto Scan</Text>
                </TouchableOpacity>

                <TouchableOpacity 
                  onPress={() => setScanMethod('TRIGGER')}
                  className={`flex-1 p-3 rounded-lg border flex-row items-center justify-center gap-2 ${scanMethod === 'TRIGGER' ? 'border-blue-400 bg-blue-500/15' : 'border-gray-700 bg-gray-900'}`}
                >
                  <ScanBarcode size={16} color={scanMethod === 'TRIGGER' ? '#60A5FA' : '#9CA3AF'} />
                  <Text className={`font-bold text-sm ${scanMethod === 'TRIGGER' ? 'text-blue-400' : 'text-gray-300'}`}>Button Mode</Text>
                </TouchableOpacity>
              </View>
            </View>
          )}

          {/* Flashlight Toggle */}
          {scannerMode === 'CAMERA' && (
            <View className="flex-row p-4 rounded-xl border border-gray-800 bg-scanner-card items-center justify-between">
              <View className="flex-row items-center gap-3">
                <View className="w-10 h-10 rounded-full bg-gray-800 items-center justify-center">
                  <Flashlight size={20} color={isFlashlightEnabled ? '#4ADE80' : '#666'} />
                </View>
                <View>
                  <Text className="font-bold text-lg text-white">Use Flashlight</Text>
                  <Text className="text-sm text-gray-400">Turn on torch when scanning</Text>
                </View>
              </View>
              <Switch 
                value={isFlashlightEnabled}
                onValueChange={toggleFlashlight}
                trackColor={{ false: '#333', true: '#4ADE80' }}
                thumbColor={'#fff'}
              />
            </View>
          )}

          {/* Scanner Beep Sound Toggle */}
          <View className="flex-row p-4 rounded-xl border border-gray-800 bg-scanner-card items-center justify-between">
            <View className="flex-row items-center gap-3 flex-1 mr-3">
              <View className="w-10 h-10 rounded-full bg-gray-800 items-center justify-center">
                <Volume2 size={20} color={isBeepEnabled !== false ? '#4ADE80' : '#666'} />
              </View>
              <View className="flex-1">
                <View className="flex-row items-center gap-2">
                  <Text className="font-bold text-lg text-white">Scanner Ring Sound</Text>
                  {isBeepEnabled !== false && (
                    <TouchableOpacity 
                      onPress={playScanBeep} 
                      className="px-2 py-0.5 bg-gray-800 border border-gray-700 rounded-md"
                    >
                      <Text className="text-[11px] font-bold text-scanner-accent">Test Ring</Text>
                    </TouchableOpacity>
                  )}
                </View>
                <Text className="text-sm text-gray-400">Play audio ring upon barcode scan</Text>
              </View>
            </View>
            <Switch 
              value={isBeepEnabled !== false}
              onValueChange={toggleBeep}
              trackColor={{ false: '#333', true: '#4ADE80' }}
              thumbColor={'#fff'}
            />
          </View>
        </View>

        {/* Server & Backend Configuration (For Local Wi-Fi or Production) */}
        <Text className="text-lg font-bold mb-2 text-gray-300">Backend Server Connection</Text>
        <Text className="text-xs text-gray-400 mb-4">
          Configure Wi-Fi local IP (e.g. http://192.168.1.10:8000/api) for local testing, or your Live Production domain (https://api.yourdomain.com/api) when going live.
        </Text>

        <View className="bg-scanner-card p-4 rounded-xl border border-gray-800 mb-8">
          <View className="flex-row items-center space-x-2 mb-3">
            <Server size={18} color="#4ADE80" />
            <Text className="text-xs font-semibold text-gray-300">ACTIVE SERVER URL</Text>
          </View>

          <View className="bg-black border border-gray-800 rounded-xl px-4 py-3 mb-3">
            <TextInput
              className="text-white text-sm font-mono"
              placeholder="http://192.168.1.10:8000/api"
              placeholderTextColor="#666"
              autoCapitalize="none"
              autoCorrect={false}
              value={urlInput}
              onChangeText={setUrlInput}
            />
          </View>

          {testResult && (
            <View className={`p-3 rounded-xl mb-3 flex-row items-center space-x-2 ${testResult.success ? 'bg-emerald-950/60 border border-emerald-500/40' : 'bg-red-950/60 border border-red-500/40'}`}>
              {testResult.success ? (
                <CheckCircle2 size={16} color="#10B981" />
              ) : (
                <XCircle size={16} color="#EF4444" />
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
              disabled={testing}
            >
              {testing ? (
                <ActivityIndicator size="small" color="#4ADE80" />
              ) : (
                <>
                  <RefreshCw size={15} color="#4ADE80" />
                  <Text className="text-white font-semibold text-xs">Test Ping</Text>
                </>
              )}
            </TouchableOpacity>

            <TouchableOpacity
              className="flex-1 bg-scanner-accent py-3 rounded-xl items-center justify-center"
              onPress={handleSave}
              disabled={saving}
            >
              <Text className="text-black font-bold text-xs">Save & Apply</Text>
            </TouchableOpacity>
          </View>

          <TouchableOpacity
            className="py-1 items-center"
            onPress={handleReset}
          >
            <Text className="text-gray-500 text-xs">Reset to Default ({DEFAULT_API_URL})</Text>
          </TouchableOpacity>
        </View>

        {/* Account & Session Management */}
        <Text className="text-lg font-bold mb-2 text-gray-300">Account & Session</Text>
        <Text className="text-xs text-gray-400 mb-4">
          Manage your currently active staff session and store access.
        </Text>

        <View className="bg-scanner-card p-4 rounded-xl border border-gray-800 mb-8">
          <View className="flex-row items-center justify-between pb-3 border-b border-gray-800/80 mb-3">
            <View className="flex-row items-center space-x-3">
              <View className="w-10 h-10 rounded-full bg-emerald-500/10 border border-emerald-500/20 items-center justify-center">
                <User size={20} color="#10B981" />
              </View>
              <View>
                <Text className="text-white font-bold text-base">
                  {user?.name || user?.phone || 'Store Staff'}
                </Text>
                <Text className="text-gray-400 text-xs">
                  {user?.phone ? `+91 ${user.phone}` : (user?.email || 'Logged in')} • {user?.role?.replace(/_/g, ' ') || 'Staff'}
                </Text>
                {(pairedStore?.name || activeStoreObj?.name) && (
                  <Text className="text-emerald-400 text-[11px] font-semibold mt-0.5">
                    RETAIL POS · {pairedStore?.name || activeStoreObj?.name} · {counterName || 'Counter 1'}
                  </Text>
                )}
              </View>
            </View>
            <View className="bg-emerald-950/60 border border-emerald-500/30 px-2.5 py-1 rounded-full">
              <Text className="text-emerald-400 text-[10px] font-bold uppercase tracking-wider">Active</Text>
            </View>
          </View>

          <TouchableOpacity
            className="bg-red-500/10 border border-red-500/30 active:bg-red-500/20 py-3.5 px-4 rounded-xl flex-row items-center justify-center space-x-2 mt-1"
            onPress={handleLogoutPress}
            activeOpacity={0.7}
          >
            <LogOut size={18} color="#EF4444" />
            <Text className="text-red-400 font-bold text-sm">Log Out from Device</Text>
          </TouchableOpacity>
        </View>

        {/* Footer Info */}
        <View className="items-center pb-8">
          <Text className="text-gray-600 text-xs font-medium">FinovaPOS Store Ops • v{Constants.expoConfig?.version || '1.1.0'}</Text>
        </View>

      </ScrollView>
    </SafeAreaView>
  );
}
