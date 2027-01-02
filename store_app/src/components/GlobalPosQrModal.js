import React from 'react';
import {
  View,
  Text,
  Modal,
  Image,
  TouchableOpacity,
  Linking,
  StyleSheet,
  ScrollView,
  Dimensions
} from 'react-native';
import { QrCode, X, Store, ExternalLink, ShieldCheck, CheckCircle2 } from 'lucide-react-native';
import { usePosDisplayStore } from '../store/usePosDisplayStore';
import { useSettingsStore } from '../store/useSettingsStore';

const { width: SCREEN_WIDTH, height: SCREEN_HEIGHT } = Dimensions.get('window');

export default function GlobalPosQrModal() {
  const displayData = usePosDisplayStore((s) => s.displayData);
  const isModalVisible = usePosDisplayStore((s) => s.isModalVisible);
  const closeModal = usePosDisplayStore((s) => s.closeModal);
  const counterName = useSettingsStore((s) => s.counterName) || 'Counter 1';

  if (!isModalVisible || !displayData || !displayData.qr_base64) {
    return null;
  }

  const handleOpenUpiApp = () => {
    if (displayData?.upi_url) {
      Linking.openURL(displayData.upi_url).catch(() => {});
    }
  };

  const amount = Number(displayData?.qr_amount || displayData?.total_amount || 0).toFixed(2);
  const itemsCount = displayData?.items_count || (displayData?.items ? displayData.items.length : 0);
  const itemsPreview = Array.isArray(displayData?.items) && displayData.items.length > 0
    ? displayData.items.map(i => i.name).slice(0, 3).join(', ') + (displayData.items.length > 3 ? '...' : '')
    : '';

  return (
    <Modal
      visible={isModalVisible}
      transparent={true}
      animationType="fade"
      statusBarTranslucent={true}
      onRequestClose={closeModal}
    >
      <View style={styles.backdrop}>
        <View style={styles.cardContainer}>
          {/* Header with Title and 'X' Close Button */}
          <View style={styles.header}>
            <View style={styles.headerLeft}>
              <View style={styles.iconCircle}>
                <QrCode size={18} color="#10B981" />
              </View>
              <View style={{ marginLeft: 10 }}>
                <Text style={styles.headerTitle}>Counter UPI Payment</Text>
                <Text style={styles.headerSubtitle}>
                  {displayData?.payee_name || 'FinovaPOS Store'} • {displayData?.counter_name || counterName}
                </Text>
              </View>
            </View>

            {/* Circular 'X' Dismiss Button */}
            <TouchableOpacity
              style={styles.closeButton}
              onPress={closeModal}
              activeOpacity={0.7}
              hitSlop={{ top: 14, bottom: 14, left: 14, right: 14 }}
            >
              <X size={18} color="#9CA3AF" />
            </TouchableOpacity>
          </View>

          <ScrollView 
            contentContainerStyle={styles.scrollContent} 
            showsVerticalScrollIndicator={false}
            bounces={false}
          >
            {/* Live Indicator Banner */}
            <View style={styles.liveBanner}>
              <View style={styles.pulseDot} />
              <Text style={styles.liveBannerText}>
                UPI PAYMENT SELECTED ON POS (₹{amount})
              </Text>
            </View>

            {/* High-Resolution Dynamic Bill QR Card */}
            <View style={styles.qrWrapper}>
              <Image
                source={{ uri: displayData.qr_base64 }}
                style={styles.qrImage}
                resizeMode="contain"
              />
            </View>

            {/* Locked Bill Amount */}
            <View style={styles.amountContainer}>
              <Text style={styles.currencySymbol}>₹</Text>
              <Text style={styles.amountText}>{amount}</Text>
            </View>
            <Text style={styles.prefilledNotice}>
              Amount is locked & pre-filled in QR
            </Text>

            {/* Items summary preview if cart items are present */}
            {itemsCount > 0 && (
              <View style={styles.cartPreviewBox}>
                <Text style={styles.cartPreviewTitle}>
                  {itemsCount} {itemsCount === 1 ? 'item' : 'items'} in this bill:
                </Text>
                {itemsPreview ? (
                  <Text style={styles.cartPreviewItems} numberOfLines={2}>
                    {itemsPreview}
                  </Text>
                ) : null}
              </View>
            )}

            {/* UPI ID Pill */}
            {displayData?.payee_vpa ? (
              <View style={styles.vpaPill}>
                <Text style={styles.vpaLabel}>UPI ID:</Text>
                <Text style={styles.vpaValue}>{displayData.payee_vpa}</Text>
              </View>
            ) : null}

            {/* Supported App Badges */}
            <View style={styles.appsRow}>
              <View style={styles.appChip}><Text style={styles.appChipText}>GPay</Text></View>
              <View style={styles.appChip}><Text style={styles.appChipText}>PhonePe</Text></View>
              <View style={styles.appChip}><Text style={styles.appChipText}>Paytm</Text></View>
              <View style={styles.appChip}><Text style={styles.appChipText}>BHIM</Text></View>
            </View>

            {/* Open in UPI App Intent button */}
            {displayData?.upi_url ? (
              <TouchableOpacity
                style={styles.payAppButton}
                onPress={handleOpenUpiApp}
                activeOpacity={0.8}
              >
                <ExternalLink size={16} color="#FFFFFF" />
                <Text style={styles.payAppButtonText}>Open in UPI App</Text>
              </TouchableOpacity>
            ) : null}

            {/* Dismiss note */}
            <View style={styles.footerNote}>
              <ShieldCheck size={14} color="#10B981" />
              <Text style={styles.footerNoteText}>
                Tap 'X' above to close. Re-open anytime from Home tab.
              </Text>
            </View>
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: {
    flex: 1,
    backgroundColor: 'rgba(0, 0, 0, 0.75)',
    justifyContent: 'center',
    alignItems: 'center',
    paddingHorizontal: 20,
  },
  cardContainer: {
    width: '100%',
    maxWidth: 360,
    maxHeight: SCREEN_HEIGHT * 0.88,
    backgroundColor: '#18181B',
    borderRadius: 24,
    borderWidth: 1.5,
    borderColor: '#10B981',
    overflow: 'hidden',
    shadowColor: '#10B981',
    shadowOffset: { width: 0, height: 6 },
    shadowOpacity: 0.35,
    shadowRadius: 16,
    elevation: 10,
  },
  header: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: 16,
    paddingVertical: 14,
    backgroundColor: '#1F1F23',
    borderBottomWidth: 1,
    borderBottomColor: '#27272A',
  },
  headerLeft: {
    flexDirection: 'row',
    alignItems: 'center',
    flex: 1,
  },
  iconCircle: {
    width: 34,
    height: 34,
    borderRadius: 17,
    backgroundColor: 'rgba(16, 185, 129, 0.15)',
    justifyContent: 'center',
    alignItems: 'center',
    borderWidth: 1,
    borderColor: 'rgba(16, 185, 129, 0.3)',
  },
  headerTitle: {
    color: '#FFFFFF',
    fontSize: 15,
    fontWeight: '800',
  },
  headerSubtitle: {
    color: '#9CA3AF',
    fontSize: 11,
    marginTop: 1,
  },
  closeButton: {
    width: 32,
    height: 32,
    borderRadius: 16,
    backgroundColor: '#27272A',
    justifyContent: 'center',
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#3F3F46',
  },
  scrollContent: {
    padding: 16,
    alignItems: 'center',
  },
  liveBanner: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#064E3B',
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: '#059669',
    marginBottom: 14,
  },
  pulseDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
    backgroundColor: '#10B981',
    marginRight: 8,
  },
  liveBannerText: {
    color: '#D1FAE5',
    fontSize: 11,
    fontWeight: '800',
    letterSpacing: 0.5,
  },
  qrWrapper: {
    backgroundColor: '#FFFFFF',
    padding: 12,
    borderRadius: 18,
    borderWidth: 3,
    borderColor: '#E5E7EB',
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 4 },
    shadowOpacity: 0.15,
    shadowRadius: 8,
    elevation: 4,
    marginBottom: 10,
  },
  qrImage: {
    width: 210,
    height: 210,
  },
  amountContainer: {
    flexDirection: 'row',
    alignItems: 'baseline',
    marginTop: 4,
  },
  currencySymbol: {
    color: '#10B981',
    fontSize: 22,
    fontWeight: '900',
    marginRight: 2,
  },
  amountText: {
    color: '#FFFFFF',
    fontSize: 32,
    fontWeight: '900',
    letterSpacing: 0.5,
  },
  prefilledNotice: {
    color: '#10B981',
    fontSize: 11,
    fontWeight: '700',
    marginTop: 2,
    marginBottom: 10,
  },
  cartPreviewBox: {
    width: '100%',
    backgroundColor: '#27272A',
    borderRadius: 12,
    paddingHorizontal: 12,
    paddingVertical: 8,
    marginBottom: 10,
    borderWidth: 1,
    borderColor: '#3F3F46',
  },
  cartPreviewTitle: {
    color: '#E4E4E7',
    fontSize: 12,
    fontWeight: '700',
  },
  cartPreviewItems: {
    color: '#9CA3AF',
    fontSize: 11,
    marginTop: 2,
    lineHeight: 15,
  },
  vpaPill: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#18181B',
    paddingHorizontal: 12,
    paddingVertical: 5,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: '#3F3F46',
    marginBottom: 10,
  },
  vpaLabel: {
    color: '#71717A',
    fontSize: 11,
    fontWeight: '700',
    marginRight: 6,
  },
  vpaValue: {
    color: '#A1A1AA',
    fontSize: 12,
    fontWeight: '600',
  },
  appsRow: {
    flexDirection: 'row',
    gap: 6,
    marginBottom: 14,
  },
  appChip: {
    backgroundColor: '#1E1E24',
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: '#3F3F46',
  },
  appChipText: {
    color: '#D4D4D8',
    fontSize: 10,
    fontWeight: '700',
  },
  payAppButton: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#10B981',
    width: '100%',
    paddingVertical: 12,
    borderRadius: 12,
    gap: 6,
    marginBottom: 10,
  },
  payAppButtonText: {
    color: '#FFFFFF',
    fontSize: 14,
    fontWeight: 'bold',
  },
  footerNote: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    marginTop: 2,
  },
  footerNoteText: {
    color: '#71717A',
    fontSize: 10,
    textAlign: 'center',
  },
});
