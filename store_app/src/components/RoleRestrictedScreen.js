/** @jsxImportSource react */
import React from 'react';
import { View, Text, TouchableOpacity, StyleSheet } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { ShieldAlert, ArrowLeft } from 'lucide-react-native';
import { useAuthStore } from '../store/useAuthStore';
import { resolveStoreAppAccess } from '../config/rbac';

export default function RoleRestrictedScreen({ navigation, title, reason }) {
  return (
    <SafeAreaView style={styles.container}>
      <View style={styles.card}>
        <View style={styles.iconCircle}>
          <ShieldAlert size={34} color="#F59E0B" />
        </View>
        <Text style={styles.title}>{title || 'Module Restricted'}</Text>
        <Text style={styles.subtitle}>
          {reason || 'Your current staff role or assigned store facility type does not have permission for this module.'}
        </Text>
        {navigation?.canGoBack?.() && (
          <TouchableOpacity style={styles.btn} onPress={() => navigation.goBack()} activeOpacity={0.8}>
            <ArrowLeft size={16} color="#000" style={{ marginRight: 6 }} />
            <Text style={styles.btnText}>Back to Operations Home</Text>
          </TouchableOpacity>
        )}
      </View>
    </SafeAreaView>
  );
}

export function withStoreAccessGuard(loader, capabilityKey, title, reason) {
  return function GuardedScreen(props) {
    const user = useAuthStore((s) => s.user);
    const access = resolveStoreAppAccess(user);
    if (!access[capabilityKey]) {
      return <RoleRestrictedScreen navigation={props.navigation} title={title} reason={reason} />;
    }
    const Screen = loader();
    return <Screen {...props} />;
  };
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0A0E1A',
    justifyContent: 'center',
    alignItems: 'center',
    padding: 24,
  },
  card: {
    width: '100%',
    backgroundColor: '#151C2C',
    borderRadius: 20,
    padding: 24,
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#374151',
  },
  iconCircle: {
    width: 64,
    height: 64,
    borderRadius: 32,
    backgroundColor: 'rgba(245, 158, 11, 0.14)',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 16,
  },
  title: {
    color: '#FFFFFF',
    fontSize: 18,
    fontWeight: '800',
    marginBottom: 8,
    textAlign: 'center',
  },
  subtitle: {
    color: '#9CA3AF',
    fontSize: 13,
    lineHeight: 20,
    textAlign: 'center',
    marginBottom: 20,
  },
  btn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#00E676',
    paddingHorizontal: 18,
    paddingVertical: 11,
    borderRadius: 12,
  },
  btnText: {
    color: '#000000',
    fontWeight: '700',
    fontSize: 13,
  },
});
