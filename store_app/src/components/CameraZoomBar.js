import React from 'react';
import { View, Text, TouchableOpacity, StyleSheet, Vibration } from 'react-native';
import { Minus, Plus } from 'lucide-react-native';

const PRESETS = [
  { label: '1x', val: 0.0 },
  { label: '1.5x', val: 0.15 },
  { label: '2x', val: 0.30 },
  { label: '3x', val: 0.50 },
];

export default function CameraZoomBar({ zoom, onZoomChange }) {
  const currentZoom = typeof zoom === 'number' && !isNaN(zoom) ? zoom : 0;

  const handleSelect = (val) => {
    try {
      Vibration.vibrate(15);
    } catch (_) {}
    onZoomChange(val);
  };

  const handleStep = (delta) => {
    try {
      Vibration.vibrate(15);
    } catch (_) {}
    const next = Math.max(0, Math.min(1, Number((currentZoom + delta).toFixed(2))));
    onZoomChange(next);
  };

  const isPresetActive = (presetVal) => Math.abs(currentZoom - presetVal) < 0.05;
  const isAnyPresetActive = PRESETS.some((p) => isPresetActive(p.val));

  // Human-readable zoom factor (1x to 5x)
  const currentMultiplier = (1 + currentZoom * 4).toFixed(1) + 'x';

  return (
    <View style={styles.container}>
      {/* Minus Button */}
      <TouchableOpacity
        onPress={() => handleStep(-0.05)}
        style={styles.stepBtn}
        hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}
      >
        <Minus size={15} color="#E5E7EB" />
      </TouchableOpacity>

      {/* Preset Pills */}
      <View style={styles.pillsRow}>
        {PRESETS.map((p) => {
          const isActive = isPresetActive(p.val);
          return (
            <TouchableOpacity
              key={p.label}
              onPress={() => handleSelect(p.val)}
              style={[
                styles.pill,
                isActive && styles.pillActive,
              ]}
              activeOpacity={0.7}
            >
              <Text
                style={[
                  styles.pillText,
                  isActive && styles.pillTextActive,
                ]}
              >
                {p.label}
              </Text>
            </TouchableOpacity>
          );
        })}

        {/* If user fine-tuned with +/- to a custom zoom, show active custom chip */}
        {!isAnyPresetActive && (
          <View style={[styles.pill, styles.pillActive]}>
            <Text style={[styles.pillText, styles.pillTextActive]}>
              {currentMultiplier}
            </Text>
          </View>
        )}
      </View>

      {/* Plus Button */}
      <TouchableOpacity
        onPress={() => handleStep(0.05)}
        style={styles.stepBtn}
        hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}
      >
        <Plus size={15} color="#E5E7EB" />
      </TouchableOpacity>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: 'rgba(0, 0, 0, 0.72)',
    paddingHorizontal: 8,
    paddingVertical: 5,
    borderRadius: 30,
    borderWidth: 1,
    borderColor: 'rgba(255, 255, 255, 0.16)',
    alignSelf: 'center',
    gap: 4,
    shadowColor: '#000',
    shadowOffset: { width: 0, height: 2 },
    shadowOpacity: 0.4,
    shadowRadius: 4,
    elevation: 4,
  },
  stepBtn: {
    width: 28,
    height: 28,
    borderRadius: 14,
    backgroundColor: 'rgba(255, 255, 255, 0.1)',
    justifyContent: 'center',
    alignItems: 'center',
  },
  pillsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
  },
  pill: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 16,
    backgroundColor: 'transparent',
    minWidth: 36,
    alignItems: 'center',
    justifyContent: 'center',
  },
  pillActive: {
    backgroundColor: 'rgba(255, 255, 255, 0.22)',
    borderWidth: 1,
    borderColor: '#FFD700',
  },
  pillText: {
    color: '#D1D5DB',
    fontSize: 12,
    fontWeight: '600',
  },
  pillTextActive: {
    color: '#FFD700',
    fontWeight: 'bold',
  },
});
