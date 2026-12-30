import React from 'react';
import { Switch, Text, TextInput, TouchableOpacity, View } from 'react-native';
import {
  POLICY_TYPE_CHOICES,
  SKU_STATUS_CHOICES,
  TEMPERATURE_ZONE_CHOICES,
} from './catalogOptions';

export default function OperationalPolicyFields({ form, setForm, styles, isPrivileged = false }) {
  const renderPills = (label, choices, currentValue, onSelect) => (
    <View style={styles.inputGroup}>
      <Text style={styles.label}>{label}</Text>
      <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 6 }}>
        {choices.map((c) => {
          const isSel = currentValue === c.id;
          return (
            <TouchableOpacity
              key={c.id}
              onPress={() => onSelect(c.id)}
              style={[styles.unitPill, isSel && styles.unitPillActive]}
            >
              <Text style={[styles.unitPillText, isSel && styles.unitPillTextActive]}>
                {c.label}
              </Text>
            </TouchableOpacity>
          );
        })}
      </View>
    </View>
  );

  const visibleStatusChoices = isPrivileged
    ? SKU_STATUS_CHOICES
    : SKU_STATUS_CHOICES.filter(
        (c) => c.id === 'DRAFT' || c.id === 'PENDING_VERIFICATION' || c.id === form.sku_status
      );

  return (
    <View>
      <View style={styles.inputGroup}>
        <Text style={styles.label}>Allergen Advisory</Text>
        <TextInput
          style={styles.textInput}
          value={form.allergens}
          onChangeText={(val) => setForm((prev) => ({ ...prev, allergens: val }))}
          placeholder="e.g. Contains Milk, Wheat, Peanuts"
          placeholderTextColor="#666"
        />
      </View>

      {renderPills(
        'Storage Temperature Zone',
        TEMPERATURE_ZONE_CHOICES,
        form.temperature_zone || 'AMBIENT',
        (val) => setForm((prev) => ({ ...prev, temperature_zone: val }))
      )}

      {renderPills(
        isPrivileged ? 'SKU Lifecycle Status' : 'SKU Lifecycle Status (Staff: Draft / Submit)',
        visibleStatusChoices,
        form.sku_status || 'DRAFT',
        (val) => setForm((prev) => ({ ...prev, sku_status: val, is_active: val === 'LIVE' }))
      )}

      {renderPills(
        'Return & Exchange Policy',
        POLICY_TYPE_CHOICES,
        form.policy_type || 'NON_RETURNABLE',
        (val) =>
          setForm((prev) => ({
            ...prev,
            policy_type: val,
            is_exchangeable: val !== 'NON_RETURNABLE',
          }))
      )}

      <View style={styles.row}>
        <View style={[styles.inputGroup, { flex: 1 }]}>
          <Text style={styles.label}>Return Window (Days)</Text>
          <TextInput
            style={[styles.textInput, { fontFamily: 'monospace' }]}
            value={form.return_window_days}
            onChangeText={(val) => setForm((prev) => ({ ...prev, return_window_days: val }))}
            keyboardType="numeric"
            placeholder="0"
            placeholderTextColor="#666"
          />
        </View>
        <View style={[styles.inputGroup, { flex: 1 }]}>
          <Text style={styles.label}>Max Order Qty</Text>
          <TextInput
            style={[styles.textInput, { fontFamily: 'monospace' }]}
            value={form.max_order_quantity}
            onChangeText={(val) => setForm((prev) => ({ ...prev, max_order_quantity: val }))}
            keyboardType="numeric"
            placeholder="No limit"
            placeholderTextColor="#666"
          />
        </View>
      </View>
    </View>
  );
}
