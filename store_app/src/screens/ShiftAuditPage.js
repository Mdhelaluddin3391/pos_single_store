import React, { useState, useCallback } from 'react';
import {
  View,
  Text,
  ScrollView,
  TouchableOpacity,
  TextInput,
  Modal,
  ActivityIndicator,
  RefreshControl,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from '@react-navigation/native';
import {
  Wallet,
  ArrowDownLeft,
  ArrowUpRight,
  CheckCircle2,
  AlertTriangle,
  RefreshCw,
  X,
} from 'lucide-react-native';

import { storeApi, getActiveStoreId } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useSettingsStore } from '../store/useSettingsStore';
import { resolveStoreAppAccess } from '../config/rbac';

const fmt = (v) => `₹${Number(v || 0).toFixed(2)}`;

export default function ShiftAuditPage() {
  const user = useAuthStore((s) => s.user);
  const counterName = useSettingsStore((s) => s.counterName) || 'Counter 1';
  const access = resolveStoreAppAccess(user);

  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [activeShift, setActiveShift] = useState(null);
  const [audit, setAudit] = useState({ counters: [], totals: {}, date: '' });
  const [errMsg, setErrMsg] = useState('');

  // Modals
  const [modalMode, setModalMode] = useState(null); // 'OPEN' | 'CLOSE' | 'TX'
  const [amountIn, setAmountIn] = useState('');
  const [noteIn, setNoteIn] = useState('');
  const [txType, setTxType] = useState('CASH_OUT');
  const [submitting, setSubmitting] = useState(false);

  const loadData = useCallback(async (isPull = false) => {
    if (isPull) setRefreshing(true);
    else setLoading(true);
    setErrMsg('');
    try {
      const storeId = getActiveStoreId() || user?.store || 1;
      const [curRes, auditRes] = await Promise.all([
        storeApi.get('/admin/pos-shifts/current_shift/', {
          params: { store_id: storeId, counter_name: counterName },
        }),
        storeApi.get('/admin/pos-shifts/daily_audit/', {
          params: { store_id: storeId },
        }),
      ]);
      setActiveShift(curRes?.data?.has_active_shift ? curRes.data.shift : null);
      if (auditRes?.data) {
        setAudit(auditRes.data);
      }
    } catch (e) {
      setErrMsg(e.response?.data?.error || 'Could not load shift cash data.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [counterName, user?.store]);

  useFocusEffect(
    useCallback(() => {
      loadData(false);
    }, [loadData])
  );

  const submitModal = async () => {
    const val = parseFloat(amountIn);
    if (Number.isNaN(val) || val < 0) {
      setErrMsg('Enter a valid cash amount.');
      return;
    }
    setSubmitting(true);
    setErrMsg('');
    try {
      const storeId = getActiveStoreId() || user?.store || 1;
      if (modalMode === 'OPEN') {
        await storeApi.post('/admin/pos-shifts/open_shift/', {
          store_id: storeId,
          counter_name: counterName,
          opening_float: val,
          notes: noteIn.trim(),
        });
      } else if (modalMode === 'CLOSE' && activeShift?.id) {
        await storeApi.post(`/admin/pos-shifts/${activeShift.id}/close_shift/`, {
          actual_closing_cash: val,
          notes: noteIn.trim(),
        });
      } else if (modalMode === 'TX' && activeShift?.id) {
        await storeApi.post(`/admin/pos-shifts/${activeShift.id}/add_transaction/`, {
          transaction_type: txType,
          amount: val,
          purpose_category: txType === 'CASH_IN' ? 'CHANGE_FLOAT' : 'SAFE_DROP',
          reason: noteIn.trim() || (txType === 'CASH_IN' ? 'Float added' : 'Cash removed'),
        });
      }
      setModalMode(null);
      setAmountIn('');
      setNoteIn('');
      await loadData(false);
    } catch (e) {
      setErrMsg(e.response?.data?.error || 'Action failed.');
    } finally {
      setSubmitting(false);
    }
  };

  const m = activeShift?.live_metrics || {};
  const expectedVal = Number(m.expected_closing_cash || 0);
  const countedNum = parseFloat(amountIn);
  const liveVariance = modalMode === 'CLOSE' && !Number.isNaN(countedNum) ? countedNum - expectedVal : null;

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: '#0E1116' }}>
      {/* Header */}
      <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 18, paddingVertical: 14, borderBottomWidth: 1, borderBottomColor: '#232936' }}>
        <View style={{ flexDirection: 'row', alignItems: 'center' }}>
          <Wallet size={20} color="#4ADE80" />
          <View style={{ marginLeft: 10 }}>
            <Text style={{ fontSize: 17, fontWeight: '800', color: '#F8FAFC' }}>Shift & Cash Audit</Text>
            <Text style={{ fontSize: 11.5, color: '#94A3B8' }}>Paired: {counterName}</Text>
          </View>
        </View>
        <TouchableOpacity onPress={() => loadData(true)} style={{ padding: 8, backgroundColor: '#151921', borderRadius: 10 }}>
          <RefreshCw size={17} color="#94A3B8" />
        </TouchableOpacity>
      </View>

      <ScrollView
        contentContainerStyle={{ padding: 16, paddingBottom: 40 }}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => loadData(true)} tintColor="#4ADE80" />}
      >
        {errMsg ? (
          <View style={{ backgroundColor: '#2B1418', borderWidth: 1, borderColor: '#DC2626', borderRadius: 10, padding: 10, marginBottom: 12 }}>
            <Text style={{ color: '#FCA5A5', fontSize: 12 }}>{errMsg}</Text>
          </View>
        ) : null}

        {loading ? (
          <ActivityIndicator size="large" color="#4ADE80" style={{ marginTop: 40 }} />
        ) : (
          <>
            {/* Active Counter Shift Card */}
            <View style={{ backgroundColor: '#151921', borderRadius: 14, padding: 16, borderWidth: 1, borderColor: '#232936', marginBottom: 16 }}>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
                <Text style={{ fontSize: 15, fontWeight: '800', color: '#F1F5F9' }}>{counterName} Drawer</Text>
                <View style={{ paddingHorizontal: 10, paddingVertical: 4, borderRadius: 99, backgroundColor: activeShift ? '#0D3324' : '#1C222D' }}>
                  <Text style={{ fontSize: 10.5, fontWeight: '800', color: activeShift ? '#4ADE80' : '#94A3B8' }}>
                    {activeShift ? `SHIFT #${activeShift.id} OPEN` : 'CLOSED'}
                  </Text>
                </View>
              </View>

              {activeShift ? (
                <>
                  <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 10, marginBottom: 14 }}>
                    {[
                      ['Opening Float', fmt(m.opening_float), '#CBD5E1'],
                      ['Cash Sales', fmt(m.cash_sales), '#4ADE80'],
                      ['UPI / Card', fmt(Number(m.upi_sales || 0) + Number(m.card_sales || 0)), '#60A5FA'],
                      ['Cash In / Out', `+${Number(m.cash_in || 0)} / -${Number(m.cash_out || 0)}`, '#FBBF24'],
                    ].map(([lbl, val, col]) => (
                      <View key={lbl} style={{ width: '48%', backgroundColor: '#0C0F14', borderRadius: 10, padding: 10 }}>
                        <Text style={{ fontSize: 11, color: '#64748B', fontWeight: '600' }}>{lbl}</Text>
                        <Text style={{ fontSize: 15, color: col, fontWeight: '800', marginTop: 2 }}>{val}</Text>
                      </View>
                    ))}
                  </View>

                  <View style={{ backgroundColor: '#0D2E20', borderRadius: 10, padding: 12, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
                    <Text style={{ color: '#A7F3D0', fontSize: 12.5, fontWeight: '700' }}>Expected Drawer Cash</Text>
                    <Text style={{ color: '#4ADE80', fontSize: 20, fontWeight: '900' }}>{fmt(m.expected_closing_cash)}</Text>
                  </View>

                  <View style={{ flexDirection: 'row', gap: 8 }}>
                    <TouchableOpacity
                      onPress={() => { setTxType('CASH_IN'); setAmountIn(''); setNoteIn(''); setModalMode('TX'); }}
                      style={{ flex: 1, backgroundColor: '#1C222D', borderRadius: 9, paddingVertical: 11, flexDirection: 'row', justifyContent: 'center', alignItems: 'center' }}
                    >
                      <ArrowDownLeft size={15} color="#4ADE80" />
                      <Text style={{ color: '#E2E8F0', fontSize: 12, fontWeight: '700', marginLeft: 4 }}>Cash In/Out</Text>
                    </TouchableOpacity>
                    <TouchableOpacity
                      onPress={() => { setAmountIn(''); setNoteIn(''); setModalMode('CLOSE'); }}
                      style={{ flex: 1, backgroundColor: '#DC2626', borderRadius: 9, paddingVertical: 11, alignItems: 'center' }}
                    >
                      <Text style={{ color: '#FFFFFF', fontSize: 12, fontWeight: '800' }}>Close & Count</Text>
                    </TouchableOpacity>
                  </View>
                </>
              ) : (
                <>
                  <Text style={{ fontSize: 12.5, color: '#94A3B8', marginBottom: 12 }}>
                    No shift is open for {counterName}. Enter opening drawer cash to begin tracking.
                  </Text>
                  <TouchableOpacity
                    onPress={() => { setAmountIn(''); setNoteIn(''); setModalMode('OPEN'); }}
                    style={{ backgroundColor: '#16A34A', borderRadius: 10, paddingVertical: 12, alignItems: 'center' }}
                  >
                    <Text style={{ color: '#FFFFFF', fontSize: 14, fontWeight: '800' }}>Open Shift on {counterName}</Text>
                  </TouchableOpacity>
                </>
              )}
            </View>

            {/* End-of-Day Counter-wise Audit Summary */}
            <Text style={{ fontSize: 14, fontWeight: '800', color: '#E2E8F0', marginBottom: 8 }}>
              {access.canViewAllCounters ? `End-of-Day All Counters (${audit.date || 'Today'})` : `Today's Shift Summary`}
            </Text>

            {access.canViewAllCounters && audit.totals ? (
              <View style={{ backgroundColor: '#151921', borderRadius: 12, padding: 14, borderWidth: 1, borderColor: '#232936', marginBottom: 12 }}>
                <Text style={{ color: '#94A3B8', fontSize: 11, fontWeight: '700', marginBottom: 6 }}>STORE GRAND TOTAL</Text>
                <View style={{ flexDirection: 'row', justifyContent: 'space-between', marginBottom: 4 }}>
                  <Text style={{ color: '#CBD5E1', fontSize: 12.5 }}>Expected Total Drawer Cash</Text>
                  <Text style={{ color: '#4ADE80', fontSize: 13.5, fontWeight: '800' }}>{fmt(audit.totals.expected_closing_cash)}</Text>
                </View>
                <View style={{ flexDirection: 'row', justifyContent: 'space-between', marginBottom: 4 }}>
                  <Text style={{ color: '#CBD5E1', fontSize: 12.5 }}>Cash / UPI+Card Sales</Text>
                  <Text style={{ color: '#F1F5F9', fontSize: 12.5, fontWeight: '700' }}>
                    {fmt(audit.totals.cash_sales)} / {fmt(Number(audit.totals.upi_sales || 0) + Number(audit.totals.card_sales || 0))}
                  </Text>
                </View>
                <View style={{ flexDirection: 'row', justifyContent: 'space-between' }}>
                  <Text style={{ color: '#CBD5E1', fontSize: 12.5 }}>Total Variance (Short / Over)</Text>
                  <Text style={{ color: Number(audit.totals.variance || 0) < 0 ? '#F87171' : '#4ADE80', fontSize: 12.5, fontWeight: '800' }}>
                    {Number(audit.totals.variance || 0) >= 0 ? '+' : ''}{Number(audit.totals.variance || 0).toFixed(2)}
                  </Text>
                </View>
              </View>
            ) : null}

            {(audit.counters || []).length === 0 ? (
              <Text style={{ color: '#64748B', fontSize: 12.5, textAlign: 'center', marginTop: 12 }}>
                No shifts recorded for today yet.
              </Text>
            ) : (
              audit.counters.map((r) => {
                const v = r.variance;
                const vColor = v === null || v === undefined ? '#94A3B8' : Math.abs(v) < 0.01 ? '#4ADE80' : v < 0 ? '#F87171' : '#FBBF24';
                return (
                  <View key={r.shift_id} style={{ backgroundColor: '#151921', borderRadius: 12, padding: 14, borderWidth: 1, borderColor: '#232936', marginBottom: 10 }}>
                    <View style={{ flexDirection: 'row', justifyContent: 'space-between', marginBottom: 6 }}>
                      <Text style={{ color: '#F8FAFC', fontSize: 14, fontWeight: '800' }}>{r.counter_name} · #{r.shift_id}</Text>
                      <Text style={{ color: r.status === 'OPEN' ? '#4ADE80' : '#94A3B8', fontSize: 11, fontWeight: '800' }}>{r.status}</Text>
                    </View>
                    <Text style={{ color: '#64748B', fontSize: 11.5, marginBottom: 6 }}>{r.cashier_name} · {r.total_bills || 0} bills</Text>
                    <View style={{ flexDirection: 'row', justifyContent: 'space-between' }}>
                      <Text style={{ color: '#94A3B8', fontSize: 12 }}>Open: {fmt(r.opening_float)} · Cash: {fmt(r.cash_sales)}</Text>
                      <Text style={{ color: '#F1F5F9', fontSize: 12, fontWeight: '800' }}>Exp: {fmt(r.expected_closing_cash)}</Text>
                    </View>
                    {v !== null && v !== undefined && (
                      <Text style={{ color: vColor, fontSize: 11.5, fontWeight: '700', marginTop: 4 }}>
                        Counted: {fmt(r.actual_closing_cash)} · Variance: {v >= 0 ? '+' : ''}{Number(v).toFixed(2)}
                      </Text>
                    )}
                  </View>
                );
              })
            )}
          </>
        )}
      </ScrollView>

      {/* Action Modal */}
      <Modal visible={Boolean(modalMode)} transparent animationType="fade" onRequestClose={() => setModalMode(null)}>
        <View style={{ flex: 1, backgroundColor: 'rgba(0,0,0,0.75)', justifyContent: 'center', padding: 20 }}>
          <View style={{ backgroundColor: '#151921', borderRadius: 16, padding: 20, borderWidth: 1, borderColor: '#232936' }}>
            <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <Text style={{ color: '#F1F5F9', fontSize: 16, fontWeight: '800' }}>
                {modalMode === 'OPEN' ? 'Open Shift Drawer' : modalMode === 'CLOSE' ? 'Close Shift & Count Cash' : 'Drawer Cash In / Out'}
              </Text>
              <TouchableOpacity onPress={() => setModalMode(null)}>
                <X size={20} color="#94A3B8" />
              </TouchableOpacity>
            </View>

            {modalMode === 'TX' && (
              <View style={{ flexDirection: 'row', gap: 8, marginBottom: 12 }}>
                {[['CASH_IN', 'Cash In (+)'], ['CASH_OUT', 'Cash Out (-)']].map(([k, lbl]) => (
                  <TouchableOpacity
                    key={k}
                    onPress={() => setTxType(k)}
                    style={{
                      flex: 1,
                      paddingVertical: 10,
                      borderRadius: 8,
                      alignItems: 'center',
                      backgroundColor: txType === k ? (k === 'CASH_IN' ? '#0D3324' : '#3B161B') : '#0C0F14',
                      borderWidth: 1,
                      borderColor: txType === k ? (k === 'CASH_IN' ? '#16A34A' : '#DC2626') : '#232936',
                    }}
                  >
                    <Text style={{ color: '#F1F5F9', fontSize: 12.5, fontWeight: '700' }}>{lbl}</Text>
                  </TouchableOpacity>
                ))}
              </View>
            )}

            <Text style={{ color: '#94A3B8', fontSize: 11.5, fontWeight: '700', marginBottom: 6 }}>
              {modalMode === 'CLOSE' ? `Actual Physical Cash Counted (Expected ${fmt(expectedVal)})` : 'Amount (₹)'}
            </Text>
            <TextInput
              value={amountIn}
              onChangeText={setAmountIn}
              keyboardType="decimal-pad"
              placeholder="0.00"
              placeholderTextColor="#475569"
              style={{ backgroundColor: '#0C0F14', borderWidth: 1, borderColor: '#232936', borderRadius: 10, padding: 12, color: '#F8FAFC', fontSize: 18, fontWeight: '800', marginBottom: 10 }}
            />

            {liveVariance !== null && (
              <View style={{ flexDirection: 'row', alignItems: 'center', marginBottom: 10 }}>
                {Math.abs(liveVariance) < 0.01 ? <CheckCircle2 size={16} color="#4ADE80" /> : <AlertTriangle size={16} color={liveVariance < 0 ? '#F87171' : '#FBBF24'} />}
                <Text style={{ marginLeft: 6, fontSize: 12.5, fontWeight: '700', color: Math.abs(liveVariance) < 0.01 ? '#4ADE80' : liveVariance < 0 ? '#F87171' : '#FBBF24' }}>
                  Variance: {liveVariance >= 0 ? '+' : ''}{liveVariance.toFixed(2)} {Math.abs(liveVariance) < 0.01 ? '(Exact Match)' : liveVariance < 0 ? '(Short)' : '(Over)'}
                </Text>
              </View>
            )}

            <TextInput
              value={noteIn}
              onChangeText={setNoteIn}
              placeholder="Note / reason (optional)"
              placeholderTextColor="#475569"
              style={{ backgroundColor: '#0C0F14', borderWidth: 1, borderColor: '#232936', borderRadius: 10, padding: 11, color: '#F1F5F9', fontSize: 13, marginBottom: 16 }}
            />

            <TouchableOpacity
              onPress={submitModal}
              disabled={submitting}
              style={{ backgroundColor: modalMode === 'CLOSE' ? '#DC2626' : '#16A34A', borderRadius: 10, paddingVertical: 13, alignItems: 'center' }}
            >
              {submitting ? (
                <ActivityIndicator color="#FFFFFF" />
              ) : (
                <Text style={{ color: '#FFFFFF', fontSize: 14, fontWeight: '800' }}>
                  {modalMode === 'OPEN' ? 'Start Shift' : modalMode === 'CLOSE' ? 'Confirm & Close Shift' : 'Record Transaction'}
                </Text>
              )}
            </TouchableOpacity>
          </View>
        </View>
      </Modal>
    </SafeAreaView>
  );
}
