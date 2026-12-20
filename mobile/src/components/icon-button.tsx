import { Image, type ImageSourcePropType, Pressable, StyleSheet } from 'react-native';

import { Colors } from '@/constants/theme';

export const Icons = {
  search: require('@/assets/images/icons/search.png'),
  chat: require('@/assets/images/icons/chat.png'),
  send: require('@/assets/images/icons/send.png'),
  back: require('@/assets/images/icons/back.png'),
  close: require('@/assets/images/icons/close.png'),
} satisfies Record<string, ImageSourcePropType>;

/** Round icon-only button. `label` is read by screen readers. */
export function IconButton({
  icon,
  label,
  onPress,
  disabled,
  tone = 'plain',
  size = 44,
}: {
  icon: keyof typeof Icons;
  label: string;
  onPress: () => void;
  disabled?: boolean;
  tone?: 'plain' | 'accent';
  size?: number;
}) {
  const c = Colors.dark;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      hitSlop={6}
      onPress={onPress}
      disabled={disabled}
      style={({ pressed }) => [
        styles.button,
        {
          width: size,
          height: size,
          borderRadius: size / 2,
          backgroundColor: tone === 'accent' ? c.accent : c.backgroundSelected,
          opacity: disabled ? 0.45 : 1,
          transform: [{ scale: pressed ? 0.94 : 1 }],
        },
      ]}>
      <Image
        source={Icons[icon]}
        style={{ width: 22, height: 22, tintColor: tone === 'accent' ? c.onAccent : c.text }}
      />
    </Pressable>
  );
}

const styles = StyleSheet.create({
  button: { alignItems: 'center', justifyContent: 'center' },
});
