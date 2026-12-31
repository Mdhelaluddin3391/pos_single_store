import React, { useEffect, useRef } from 'react';
import { View, Text, StyleSheet, Animated } from 'react-native';
import { PackageSearch } from 'lucide-react-native';

const TAGS = [
  "Precision in Every Pick.",
  "Your Store, Connected.",
  "Fast. Accurate. Reliable.",
  "Mastering the Inventory."
];

export default function SplashScreen() {
  const scaleValue = useRef(new Animated.Value(0.5)).current;
  const opacityValue = useRef(new Animated.Value(0)).current;
  
  // Pick a random tag on component mount
  const randomTag = useRef(TAGS[Math.floor(Math.random() * TAGS.length)]).current;

  useEffect(() => {
    Animated.parallel([
      Animated.spring(scaleValue, {
        toValue: 1,
        tension: 10,
        friction: 2,
        useNativeDriver: true,
      }),
      Animated.timing(opacityValue, {
        toValue: 1,
        duration: 800,
        useNativeDriver: true,
      }),
    ]).start();
  }, []);

  return (
    <View style={styles.container}>
      <Animated.View style={[styles.logoContainer, { transform: [{ scale: scaleValue }], opacity: opacityValue }]}>
        <View style={styles.iconWrapper}>
          <PackageSearch size={64} color="#4ADE80" strokeWidth={2.5} />
        </View>
        <Text style={styles.brandName}>
          <Text style={{ color: '#FFFFFF' }}>ExiDash </Text>
          <Text style={{ color: '#4ADE80' }}>Store</Text>
        </Text>
        <Text style={styles.tagline}>{randomTag}</Text>
      </Animated.View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0A0F1D', // Dark theme for Store
    justifyContent: 'center',
    alignItems: 'center',
  },
  logoContainer: {
    alignItems: 'center',
  },
  iconWrapper: {
    width: 120,
    height: 120,
    backgroundColor: 'rgba(0, 230, 118, 0.1)',
    borderRadius: 30,
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: 24,
  },
  brandName: {
    fontSize: 36,
    fontWeight: '900',
    color: '#FFFFFF',
    letterSpacing: 1,
    marginBottom: 8,
  },
  tagline: {
    fontSize: 16,
    fontWeight: '600',
    color: '#A3A3A3',
    letterSpacing: 0.5,
  },
});
