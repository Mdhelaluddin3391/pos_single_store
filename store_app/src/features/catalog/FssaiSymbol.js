import React from 'react';
import { View } from 'react-native';

export default function FssaiSymbol({ isVeg, size = 15 }) {
  const color = isVeg ? '#4ADE80' : '#EF4444';
  const innerSize = Math.max(5, Math.round(size * 0.45));
  return (
    <View
      style={{
        width: size,
        height: size,
        borderWidth: 1.5,
        borderColor: color,
        borderRadius: 3,
        alignItems: 'center',
        justifyContent: 'center',
        backgroundColor: '#161616',
      }}
    >
      <View
        style={{
          width: innerSize,
          height: innerSize,
          borderRadius: isVeg ? innerSize / 2 : 2,
          backgroundColor: color,
        }}
      />
    </View>
  );
}
