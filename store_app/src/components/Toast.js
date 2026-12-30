import React, { useEffect, useRef, useState } from 'react';
import { Animated, Text, View, StyleSheet, TouchableOpacity } from 'react-native';
import { CheckCircle, AlertCircle, Info, X } from 'lucide-react-native';
import { useToastStore } from '../store/useToastStore';
import { useSafeAreaInsets } from 'react-native-safe-area-context';

export default function Toast() {
  const visible = useToastStore((s) => s.visible);
  const message = useToastStore((s) => s.message);
  const type = useToastStore((s) => s.type);
  const hideToast = useToastStore((s) => s.hideToast);
  const [isShowing, setIsShowing] = useState(false);
  const translateY = useRef(new Animated.Value(-100)).current;
  const insets = useSafeAreaInsets();

  useEffect(() => {
    if (visible) {
      setIsShowing(true);
      Animated.spring(translateY, {
        toValue: insets.top > 0 ? insets.top + 10 : 40,
        useNativeDriver: true,
        speed: 12,
        bounciness: 6,
      }).start();

      const timer = setTimeout(() => {
        hide();
      }, 3000);

      return () => clearTimeout(timer);
    } else {
      Animated.timing(translateY, {
        toValue: -100,
        duration: 250,
        useNativeDriver: true,
      }).start(() => {
        setIsShowing(false);
      });
    }
  }, [visible, insets.top]);

  const hide = () => {
    Animated.timing(translateY, {
      toValue: -100,
      duration: 250,
      useNativeDriver: true,
    }).start(() => {
      setIsShowing(false);
      hideToast();
    });
  };

  if (!visible && !isShowing) return null;

  let bgClass = "bg-gray-800 border-gray-700";
  let icon = <Info size={24} color="#3B82F6" />;

  if (type === 'success') {
    bgClass = "bg-green-900/90 border-green-700";
    icon = <CheckCircle size={24} color="#4ADE80" />;
  } else if (type === 'error') {
    bgClass = "bg-red-900/90 border-red-700";
    icon = <AlertCircle size={24} color="#F87171" />;
  }

  return (
    <Animated.View
      style={[
        styles.container,
        { transform: [{ translateY }] }
      ]}
      className="absolute top-0 left-4 right-4 z-[9999]"
    >
      <View className={`flex-row items-center justify-between p-4 rounded-xl border shadow-xl shadow-black/50 ${bgClass}`}>
        <View className="flex-row items-center flex-1 mr-2">
          {icon}
          <Text className="text-white font-bold ml-3 text-[15px] flex-1">{message}</Text>
        </View>
        <TouchableOpacity onPress={hide} className="p-1">
          <X size={20} color="#9CA3AF" />
        </TouchableOpacity>
      </View>
    </Animated.View>
  );
}

const styles = StyleSheet.create({
  container: {
    position: 'absolute',
    top: 0,
    left: 16,
    right: 16,
    zIndex: 9999,
  },
});
