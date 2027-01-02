import React, { useState, useCallback } from 'react';
import {
  View,
  Text,
  Image,
  TouchableOpacity,
  ScrollView,
  ActivityIndicator,
  Linking,
  StyleSheet
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from '@react-navigation/native';
import {
  QrCode,
  RefreshCw,
  CheckCircle2,
  AlertCircle,
  ExternalLink,
  ShieldCheck,
  CreditCard,
  Sparkles,
  Store,
  ShoppingCart
} from 'lucide-react-native';
import { getActiveStoreId } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { usePosDisplayStore } from '../store/usePosDisplayStore';
import { useSettingsStore } from '../store/useSettingsStore';

export default function PosQrDisplayPage() {
  const user = useAuthStore(state => state.user);
  const pairedStore = useAuthStore(state => state.pairedStore);
  const counterName = useSettingsStore(state => state.counterName) || 'Counter 1';
  const activeStoreId = getActiveStoreId() || user?.store || 1;

  const displayState = usePosDisplayStore(state => state.displayData);
  const wsConnected = usePosDisplayStore(state => state.wsConnected);
  const fetchLatestState = usePosDisplayStore(state => state.fetchLatestState);
  const closeModal = usePosDisplayStore(state => state.closeModal);

  const [loading, setLoading] = useState(false);

  const fetchDisplayState = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      await fetchLatestState();
    } finally {
      if (!silent) setLoading(false);
    }
  }, [fetchLatestState]);

  // When visiting this dedicated full-screen page, dismiss the global overlay modal
  useFocusEffect(
    useCallback(() => {
      closeModal();
      fetchDisplayState(true);
    }, [closeModal, fetchDisplayState])
  );

  const handleOpenUpiApp = () => {
    if (displayState?.upi_url) {
      Linking.openURL(displayState.upi_url).catch(() => {
        // Fallback or ignore if no UPI app installed on this device
      });
    }
  };

  const hasQr = Boolean(displayState?.qr_base64);
  const totalBillAmt = Number(displayState?.total_amount || 0);
  const qrPayAmt = Number(displayState?.qr_amount || totalBillAmt || 0);
  const isSplitUpi = totalBillAmt > 0 && qrPayAmt > 0 && Math.abs(qrPayAmt - totalBillAmt) > 0.01;
  const isLiveBill = displayState?.status === 'ACTIVE' && (qrPayAmt > 0 || totalBillAmt > 0);

  return (
    <SafeAreaView style={styles.container}>
      {/* Top Header */}
      <View style={styles.header}>
        <View style={styles.headerLeft}>
          <Store size={22} color="#10B981" />
          <View style={{ marginLeft: 8 }}>
            <Text style={styles.headerTitle}>Counter QR & Pay</Text>
            <Text style={styles.headerSubtitle}>
              {pairedStore?.name || displayState?.payee_name || `Store #${activeStoreId}`} • {displayState?.counter_name || counterName}
            </Text>
          </View>
        </View>

        <View style={styles.headerRight}>
          <View style={[styles.statusBadge, { backgroundColor: wsConnected ? '#064E3B' : '#78350F' }]}>
            <View style={[styles.statusDot, { backgroundColor: wsConnected ? '#10B981' : '#F59E0B' }]} />
            <Text style={[styles.statusText, { color: wsConnected ? '#A7F3D0' : '#FDE68A' }]}>
              {wsConnected ? (isLiveBill ? 'Live Bill' : 'Ready') : 'Connecting'}
            </Text>
          </View>

          <TouchableOpacity
            onPress={() => fetchDisplayState(false)}
            style={styles.refreshButton}
            disabled={loading}
          >
            {loading ? (
              <ActivityIndicator size="small" color="#10B981" />
            ) : (
              <RefreshCw size={18} color="#9CA3AF" />
            )}
          </TouchableOpacity>
        </View>
      </View>

      <ScrollView contentContainerStyle={styles.scrollContent} showsVerticalScrollIndicator={false}>
        {hasQr ? (
          <View style={styles.activeContainer}>
            {/* Live Indicator Pill */}
            <View style={[
              styles.liveBanner, 
              { 
                backgroundColor: isLiveBill ? '#064E3B' : '#451A03',
                borderColor: isLiveBill ? '#059669' : '#D97706'
              }
            ]}>
              <View style={[styles.pulseDot, { backgroundColor: isLiveBill ? '#10B981' : '#F59E0B' }]} />
              <Text style={[styles.liveBannerText, { color: isLiveBill ? '#D1FAE5' : '#FEF3C7' }]}>
                {isLiveBill
                  ? (isSplitUpi
                      ? `SPLIT UPI PAYABLE (₹${qrPayAmt.toFixed(2)} of ₹${totalBillAmt.toFixed(2)})`
                      : `BILL PAYMENT READY (₹${qrPayAmt.toFixed(2)})`)
                  : 'STORE COUNTER QR (STANDBY)'}
              </Text>
            </View>

            {/* Live Cart Items Breakdown */}
            {isLiveBill && Array.isArray(displayState.items) && displayState.items.length > 0 && (
              <View style={styles.cartCard}>
                <View style={styles.cartHeaderRow}>
                  <View style={{ flexDirection: 'row', alignItems: 'center' }}>
                    <ShoppingCart size={18} color="#10B981" />
                    <Text style={styles.cartHeaderTitle}>Live Bill Items</Text>
                  </View>
                  <View style={styles.itemCountBadge}>
                    <Text style={styles.itemCountBadgeText}>
                      {displayState.items_count || displayState.items.length} items
                    </Text>
                  </View>
                </View>

                {/* Items List */}
                <View style={styles.cartItemsList}>
                  {displayState.items.map((item, idx) => {
                    const itemQty = Number(item.quantity) || 1;
                    const itemPrice = Number(item.price) || 0;
                    const itemMrp = Number(item.mrp) || itemPrice;
                    const itemSubtotal = itemQty * itemPrice;
                    const itemMrpTotal = itemQty * itemMrp;

                    return (
                      <View key={item.id ? `${item.id}-${idx}` : idx} style={styles.cartItemRow}>
                        <View style={{ flex: 1, marginRight: 8 }}>
                          <Text style={styles.cartItemName} numberOfLines={2}>
                            {item.name}
                          </Text>
                          <Text style={styles.cartItemMeta}>
                            {itemQty} × ₹{itemPrice.toFixed(2)}
                            {item.weight ? ` • ${item.weight}` : ''}
                          </Text>
                        </View>
                        <View style={{ alignItems: 'flex-end' }}>
                          <Text style={styles.cartItemPrice}>
                            ₹{itemSubtotal.toFixed(2)}
                          </Text>
                          {itemMrpTotal > itemSubtotal && (
                            <Text style={styles.cartItemMrp}>
                              ₹{itemMrpTotal.toFixed(2)}
                            </Text>
                          )}
                        </View>
                      </View>
                    );
                  })}
                </View>

                {/* Summary Rows */}
                <View style={styles.cartSummaryBox}>
                  {displayState.applied_discount > 0 && (
                    <View style={styles.summaryRow}>
                      <Text style={styles.summaryLabel}>Special Store Discount</Text>
                      <Text style={styles.summaryDiscount}>-₹{Number(displayState.applied_discount).toFixed(2)}</Text>
                    </View>
                  )}
                  {displayState.savings > 0 && (
                    <View style={styles.summaryRow}>
                      <Text style={styles.summaryLabel}>Total Customer Savings</Text>
                      <Text style={styles.summarySavings}>₹{Number(displayState.savings).toFixed(2)}</Text>
                    </View>
                  )}
                  <View style={[styles.summaryRow, { marginTop: 6, paddingTop: 6, borderTopWidth: 1, borderTopColor: '#2D3748' }]}>
                    <Text style={styles.summaryTotalLabel}>Total Payable</Text>
                    <Text style={styles.summaryTotalAmount}>₹{Number(displayState.total_amount).toFixed(2)}</Text>
                  </View>
                </View>
              </View>
            )}

            {/* QR Code Presentation Card */}
            <View style={styles.qrCard}>
              <Text style={styles.merchantTitle}>
                {displayState?.payee_name || 'FinovaPOS Store'}
              </Text>
              <Text style={styles.merchantSubtitle}>Scan with Any UPI App</Text>

              {/* High-Resolution Dynamic Vector/PNG QR */}
              <View style={styles.qrImageWrapper}>
                <Image
                  source={{ uri: displayState.qr_base64 }}
                  style={styles.qrImage}
                  resizeMode="contain"
                />
              </View>

              {/* Amount Display */}
              {isLiveBill ? (
                <View style={{ alignItems: 'center' }}>
                  {isSplitUpi ? (
                    <Text style={{ fontSize: 11, fontWeight: '800', color: '#10B981', marginBottom: 2 }}>
                      UPI SPLIT AMOUNT
                    </Text>
                  ) : null}
                  <View style={styles.amountContainer}>
                    <Text style={styles.currencySymbol}>₹</Text>
                    <Text style={styles.amountNumber}>
                      {qrPayAmt.toFixed(2)}
                    </Text>
                  </View>
                </View>
              ) : (
                <View style={{ marginVertical: 6, alignItems: 'center' }}>
                  <Text style={{ fontSize: 16, fontWeight: '900', color: '#10B981' }}>
                    Counter Ready for Billing
                  </Text>
                  <Text style={{ fontSize: 11, color: '#6B7280', marginTop: 2, textAlign: 'center', paddingHorizontal: 16 }}>
                    When cashier inputs items on PC, bill amount will lock here automatically.
                  </Text>
                </View>
              )}

              {/* Payee VPA Details */}
              {displayState?.payee_vpa ? (
                <View style={styles.vpaPill}>
                  <Text style={styles.vpaLabel}>UPI ID:</Text>
                  <Text style={styles.vpaValue}>{displayState.payee_vpa}</Text>
                </View>
              ) : null}

              {/* Supported Payment Apps */}
              <View style={styles.appsRow}>
                <View style={styles.appChip}><Text style={styles.appChipText}>GPay</Text></View>
                <View style={styles.appChip}><Text style={styles.appChipText}>PhonePe</Text></View>
                <View style={styles.appChip}><Text style={styles.appChipText}>Paytm</Text></View>
                <View style={styles.appChip}><Text style={styles.appChipText}>BHIM</Text></View>
                <View style={styles.appChip}><Text style={styles.appChipText}>Cred</Text></View>
              </View>

              {/* One-Tap Intent Pay Button */}
              {displayState?.upi_url ? (
                <TouchableOpacity
                  style={styles.payAppButton}
                  onPress={handleOpenUpiApp}
                  activeOpacity={0.8}
                >
                  <ExternalLink size={18} color="#FFFFFF" />
                  <Text style={styles.payAppButtonText}>Open in UPI App</Text>
                </TouchableOpacity>
              ) : null}
            </View>

            <View style={styles.activeFooter}>
              <ShieldCheck size={16} color="#10B981" />
              <Text style={styles.activeFooterText}>
                {isLiveBill 
                  ? 'Amount is locked to this exact bill. No manual amount entry needed.'
                  : 'Counter Standby: Customers can scan and pay anytime.'}
              </Text>
            </View>
          </View>
        ) : (
          <View style={styles.idleContainer}>
            <ActivityIndicator size="large" color="#10B981" />
            <Text style={[styles.idleTitle, { marginTop: 16 }]}>Loading Counter QR...</Text>
          </View>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0F172A',
  },
  header: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: 16,
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: '#1F2937',
    backgroundColor: '#18181B',
  },
  headerLeft: {
    flexDirection: 'row',
    alignItems: 'center',
  },
  headerTitle: {
    fontSize: 17,
    fontWeight: 'bold',
    color: '#FFFFFF',
  },
  headerSubtitle: {
    fontSize: 11,
    color: '#9CA3AF',
    marginTop: 1,
  },
  headerRight: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  statusBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 12,
  },
  statusDot: {
    width: 6,
    height: 6,
    borderRadius: 3,
    marginRight: 6,
  },
  statusText: {
    fontSize: 10,
    fontWeight: 'bold',
  },
  refreshButton: {
    padding: 6,
    borderRadius: 8,
    backgroundColor: '#27272A',
  },
  scrollContent: {
    flexGrow: 1,
    padding: 16,
    justifyContent: 'center',
  },
  /* ACTIVE QR STYLES */
  activeContainer: {
    alignItems: 'center',
  },
  liveBanner: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#064E3B',
    paddingHorizontal: 14,
    paddingVertical: 6,
    borderRadius: 20,
    marginBottom: 16,
    borderWidth: 1,
    borderColor: '#059669',
  },
  pulseDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
    backgroundColor: '#10B981',
    marginRight: 8,
  },
  liveBannerText: {
    fontSize: 11,
    fontWeight: '900',
    color: '#D1FAE5',
    letterSpacing: 0.5,
  },
  qrCard: {
    width: '100%',
    backgroundColor: '#FFFFFF',
    borderRadius: 24,
    padding: 24,
    alignItems: 'center',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 4 },
    shadowOpacity: 0.3,
    shadowRadius: 10,
    elevation: 8,
  },
  merchantTitle: {
    fontSize: 18,
    fontWeight: '900',
    color: '#111827',
    textAlign: 'center',
  },
  merchantSubtitle: {
    fontSize: 12,
    color: '#6B7280',
    marginTop: 2,
    marginBottom: 14,
    fontWeight: '500',
  },
  qrImageWrapper: {
    padding: 12,
    backgroundColor: '#F9FAFB',
    borderRadius: 16,
    borderWidth: 1,
    borderColor: '#E5E7EB',
    marginBottom: 14,
  },
  qrImage: {
    width: 210,
    height: 210,
  },
  amountContainer: {
    flexDirection: 'row',
    alignItems: 'baseline',
    marginBottom: 8,
  },
  currencySymbol: {
    fontSize: 22,
    fontWeight: 'bold',
    color: '#059669',
    marginRight: 4,
  },
  amountNumber: {
    fontSize: 34,
    fontWeight: '900',
    color: '#111827',
    letterSpacing: -0.5,
  },
  vpaPill: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#F3F4F6',
    paddingHorizontal: 12,
    paddingVertical: 5,
    borderRadius: 10,
    marginBottom: 14,
  },
  vpaLabel: {
    fontSize: 11,
    fontWeight: 'bold',
    color: '#6B7280',
    marginRight: 4,
  },
  vpaValue: {
    fontSize: 12,
    fontWeight: 'bold',
    color: '#1F2937',
    fontFamily: 'monospace',
  },
  appsRow: {
    flexDirection: 'row',
    gap: 6,
    marginBottom: 16,
  },
  appChip: {
    backgroundColor: '#EEF2FF',
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: '#E0E7FF',
  },
  appChipText: {
    fontSize: 10,
    fontWeight: '700',
    color: '#4338CA',
  },
  payAppButton: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#10B981',
    width: '100%',
    paddingVertical: 14,
    borderRadius: 14,
    marginTop: 4,
    gap: 8,
  },
  payAppButtonText: {
    color: '#FFFFFF',
    fontSize: 15,
    fontWeight: 'bold',
  },
  /* LIVE CART BREAKDOWN STYLES */
  cartCard: {
    backgroundColor: '#1E1E24',
    borderRadius: 16,
    borderWidth: 1,
    borderColor: '#2D3748',
    padding: 16,
    marginBottom: 16,
    width: '100%',
  },
  cartHeaderRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 12,
    paddingBottom: 8,
    borderBottomWidth: 1,
    borderBottomColor: '#2D3748',
  },
  cartHeaderTitle: {
    fontSize: 15,
    fontWeight: '800',
    color: '#FFF',
    marginLeft: 6,
  },
  itemCountBadge: {
    backgroundColor: 'rgba(16, 185, 129, 0.15)',
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: 'rgba(16, 185, 129, 0.3)',
  },
  itemCountBadgeText: {
    color: '#10B981',
    fontSize: 12,
    fontWeight: '700',
  },
  cartItemsList: {
    gap: 8,
  },
  cartItemRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'flex-start',
    paddingVertical: 4,
    borderBottomWidth: 0.5,
    borderBottomColor: '#282C34',
  },
  cartItemName: {
    color: '#F3F4F6',
    fontSize: 14,
    fontWeight: '600',
    lineHeight: 18,
  },
  cartItemMeta: {
    color: '#9CA3AF',
    fontSize: 12,
    marginTop: 2,
  },
  cartItemPrice: {
    color: '#10B981',
    fontSize: 14,
    fontWeight: '800',
  },
  cartItemMrp: {
    color: '#6B7280',
    fontSize: 11,
    textDecorationLine: 'line-through',
    marginTop: 1,
  },
  cartSummaryBox: {
    marginTop: 12,
    paddingTop: 8,
  },
  summaryRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginVertical: 2,
  },
  summaryLabel: {
    color: '#9CA3AF',
    fontSize: 13,
  },
  summaryDiscount: {
    color: '#F59E0B',
    fontSize: 13,
    fontWeight: '700',
  },
  summarySavings: {
    color: '#10B981',
    fontSize: 13,
    fontWeight: '700',
  },
  summaryTotalLabel: {
    color: '#FFF',
    fontSize: 15,
    fontWeight: '800',
  },
  summaryTotalAmount: {
    color: '#10B981',
    fontSize: 18,
    fontWeight: '900',
  },
  activeFooter: {
    flexDirection: 'row',
    alignItems: 'center',
    marginTop: 16,
    paddingHorizontal: 12,
    gap: 6,
  },
  activeFooterText: {
    fontSize: 11,
    color: '#9CA3AF',
    textAlign: 'center',
  },
  /* IDLE / NO QR STYLES */
  idleContainer: {
    alignItems: 'center',
    paddingHorizontal: 12,
  },
  idleIconCircle: {
    width: 110,
    height: 110,
    borderRadius: 55,
    backgroundColor: '#1F2937',
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: 20,
    borderWidth: 2,
    borderColor: '#374151',
  },
  idleTitle: {
    fontSize: 20,
    fontWeight: 'bold',
    color: '#FFFFFF',
    marginBottom: 8,
    textAlign: 'center',
  },
  idleSubtitle: {
    fontSize: 13,
    color: '#9CA3AF',
    textAlign: 'center',
    lineHeight: 18,
    maxWidth: 280,
    marginBottom: 24,
  },
  idleCard: {
    width: '100%',
    backgroundColor: '#1E1E24',
    borderRadius: 16,
    padding: 16,
    borderWidth: 1,
    borderColor: '#2A2A36',
    marginBottom: 24,
  },
  idleCardHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    marginBottom: 8,
  },
  idleCardTitle: {
    fontSize: 13,
    fontWeight: 'bold',
    color: '#E5E7EB',
  },
  idleCardText: {
    fontSize: 12,
    color: '#9CA3AF',
    lineHeight: 18,
  },
  checkButton: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    backgroundColor: '#1E293B',
    paddingHorizontal: 20,
    paddingVertical: 12,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#334155',
  },
  checkButtonText: {
    color: '#10B981',
    fontSize: 14,
    fontWeight: 'bold',
  },
  lastUpdatedText: {
    fontSize: 11,
    color: '#6B7280',
    marginTop: 16,
  },
});
