import React, { useRef, useEffect } from 'react';
import { View, TextInput, StyleSheet } from 'react-native';

/**
 * Industrial-grade Split Box OTP Input Component
 * 
 * Features:
 * - Individual square boxes for each digit (length configurable, default 4)
 * - Native SMS Auto-fill support (autoComplete="sms-otp", textContentType="oneTimeCode")
 * - Smart universal clipboard paste across ANY box
 * - Automatic forward focus progression
 * - Smart backspace backwards navigation
 * - Auto-submit callback onComplete when all digits are filled
 * - Dark & Light theme support
 */
export default function OtpBoxInput({
  length = 4,
  value = '',
  onChange,
  onComplete,
  autoFocus = true,
  theme = 'dark', // 'dark' (Store App) or 'light' (Customer / Rider App)
  accentColor,
}) {
  const inputRefs = useRef([]);
  const activeColor = accentColor || (theme === 'dark' ? '#00E676' : '#10B981');

  useEffect(() => {
    if (autoFocus && inputRefs.current[0]) {
      const timer = setTimeout(() => {
        inputRefs.current[0]?.focus();
      }, 150);
      return () => clearTimeout(timer);
    }
  }, [autoFocus]);

  const handleTextChange = (text, index) => {
    let cleanDigits = text.replace(/\D/g, '');

    // 1. Full paste or SMS auto-fill event (string length >= length)
    if (cleanDigits.length >= length) {
      const sliced = cleanDigits.slice(0, length);
      if (typeof onChange === 'function') {
        onChange(sliced);
      }
      const targetIndex = length - 1;
      if (targetIndex >= 0 && inputRefs.current[targetIndex]) {
        inputRefs.current[targetIndex]?.focus();
      }
      if (typeof onComplete === 'function') {
        setTimeout(() => onComplete(sliced), 100);
      }
      return;
    }

    // 2. Typing over an existing character
    if (cleanDigits.length > 1) {
      cleanDigits = cleanDigits.slice(-1);
    }

    // 3. Single digit entry
    const currentDigits = (value || '').split('');
    while (currentDigits.length < length) {
      currentDigits.push('');
    }

    currentDigits[index] = cleanDigits;
    const nextValue = currentDigits.join('').slice(0, length);

    if (typeof onChange === 'function') {
      onChange(nextValue);
    }

    // Move to next box if digit was entered
    if (cleanDigits && index < length - 1) {
      inputRefs.current[index + 1]?.focus();
    }

    // Auto-trigger completion if all boxes filled
    if (nextValue.length === length && typeof onComplete === 'function') {
      setTimeout(() => onComplete(nextValue), 100);
    }
  };

  const handleKeyPress = (e, index) => {
    if (e.nativeEvent.key === 'Backspace') {
      // If current box is empty, jump back and clear previous box
      if (!value[index] && index > 0) {
        inputRefs.current[index - 1]?.focus();
        const currentDigits = (value || '').split('');
        currentDigits[index - 1] = '';
        if (typeof onChange === 'function') {
          onChange(currentDigits.join(''));
        }
      }
    }
  };

  const isDark = theme === 'dark';
  const isSix = length >= 6;

  return (
    <View style={[styles.container, isSix && { paddingHorizontal: 0, gap: 6, marginBottom: 16 }]}>
      {Array.from({ length }).map((_, index) => {
        const digit = value && value[index] ? value[index] : '';
        const isFilled = Boolean(digit);

        return (
          <TextInput
            key={index}
            ref={(ref) => {
              inputRefs.current[index] = ref;
            }}
            style={[
              styles.box,
              isSix && styles.boxSix,
              isDark ? styles.boxDark : styles.boxLight,
              isFilled && { borderColor: activeColor, borderWidth: 1.5 },
            ]}
            keyboardType="number-pad"
            maxLength={length} // Allows full clipboard paste on any box
            value={digit}
            onChangeText={(text) => handleTextChange(text, index)}
            onKeyPress={(e) => handleKeyPress(e, index)}
            textContentType="oneTimeCode"
            autoComplete="sms-otp"
            importantForAutofill="yes"
            textAlign="center"
            selectTextOnFocus={true}
          />
        );
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    width: '100%',
    marginBottom: 24,
    paddingHorizontal: 8,
  },
  box: {
    width: 62,
    height: 64,
    borderRadius: 16,
    borderWidth: 1,
    fontSize: 26,
    fontWeight: '800',
    textAlign: 'center',
  },
  boxSix: {
    flex: 1,
    width: undefined,
    maxWidth: 48,
    height: 52,
    borderRadius: 12,
    fontSize: 21,
  },
  boxDark: {
    backgroundColor: '#0F1218',
    borderColor: '#262D3D',
    color: '#FFFFFF',
  },
  boxLight: {
    backgroundColor: '#F8FAFC',
    borderColor: '#E2E8F0',
    color: '#0F172A',
  },
});
