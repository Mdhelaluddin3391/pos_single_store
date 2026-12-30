import React from 'react';
import { SafeAreaView, StatusBar, StyleSheet, Text, View } from 'react-native';

/**
 * ExiDash POS Business — Pure Expo React Native Android App (Zero WebView / Capacitor).
 * Phase A core modules planned:
 * 1. Welcome + Native Google Sign-In (/api/auth/google-register/)
 * 2. Quick Setup Wizard (Single Store POS & Multi-Branch Retail HQ)
 * 3. Dashboard, Mobile/Tablet POS Billing, Camera Barcode Scanner
 * 4. Inventory, Stock Receiving, Suppliers, Expenses & Credit Accounts
 * 5. In-App Subscription Management via Google Play Billing (/api/saas/billing/google-play/verify/)
 */
export default function App() {
  return (
    <SafeAreaView style={styles.root}>
      <StatusBar barStyle="light-content" backgroundColor="#090D16" />
      <View style={styles.card}>
        <View style={styles.mark}>
          <Text style={styles.markText}>E</Text>
        </View>
        <Text style={styles.title}>ExiDash POS</Text>
        <Text style={styles.subtitle}>
          Pure native React Native client for single-location and multi-branch retail POS operations.
        </Text>
        <Text style={styles.meta}>API: POST /api/auth/google-register/</Text>
        <Text style={styles.meta}>Billing: Google Play Billing (OFFLINE_POS / OFFLINE_MULTI)</Text>
      </View>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  root: {
    flex: 1,
    backgroundColor: '#090D16',
    alignItems: 'center',
    justifyContent: 'center',
    padding: 24,
  },
  card: {
    width: '100%',
    maxWidth: 420,
    backgroundColor: '#0F1420',
    borderColor: '#1E293B',
    borderWidth: 1,
    borderRadius: 16,
    padding: 28,
    alignItems: 'center',
    gap: 10,
  },
  mark: {
    width: 48,
    height: 48,
    borderRadius: 12,
    backgroundColor: '#1D4ED8',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 4,
  },
  markText: {
    color: '#FFFFFF',
    fontSize: 22,
    fontWeight: '700',
  },
  title: {
    color: '#FFFFFF',
    fontSize: 22,
    fontWeight: '700',
  },
  subtitle: {
    color: '#94A3B8',
    fontSize: 13,
    textAlign: 'center',
    lineHeight: 20,
    marginBottom: 8,
  },
  meta: {
    color: '#60A5FA',
    fontSize: 11,
  },
});
