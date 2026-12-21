import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Switch,
  type SwitchProps,
  TextInput,
  type TextInputProps,
  View,
  type ViewProps,
} from 'react-native';
import { useState } from 'react';

import { ThemedText } from '@/components/themed-text';
import { Colors, Radius, Spacing } from '@/constants/theme';
import { useTheme } from '@/hooks/use-theme';

// 한국 증시 관례: 매수·상승은 빨강, 매도·하락은 파랑 (항상 글자 라벨과 함께)
export const BUY_COLOR = Colors.dark.buy;
export const SELL_COLOR = Colors.dark.sell;

/** Rounded panel with a hairline edge, like the web dashboard's panels. */
export function Card({ style, ...props }: ViewProps) {
  return <View style={[styles.card, style]} {...props} />;
}

export function Button({
  title,
  onPress,
  disabled,
  loading,
  tone = 'primary',
}: {
  title: string;
  onPress: () => void;
  disabled?: boolean;
  loading?: boolean;
  tone?: 'primary' | 'soft' | 'danger' | 'plain';
}) {
  const theme = useTheme();
  const background =
    tone === 'danger'
      ? theme.bad
      : tone === 'plain'
        ? 'transparent'
        : tone === 'soft'
          ? theme.accentSoft
          : theme.accent;
  const foreground =
    tone === 'plain' ? theme.textMuted : tone === 'soft' ? theme.accentText : theme.onAccent;
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      disabled={disabled || loading}
      style={({ pressed }) => [
        styles.button,
        {
          backgroundColor: background,
          opacity: disabled ? 0.45 : 1,
          transform: [{ scale: pressed ? 0.97 : 1 }],
        },
        tone === 'plain' && styles.plainButton,
        tone === 'soft' && styles.softButton,
      ]}>
      {loading ? (
        <ActivityIndicator color={foreground} />
      ) : (
        <ThemedText type="smallBold" style={{ color: foreground, fontSize: 16 }}>
          {title}
        </ThemedText>
      )}
    </Pressable>
  );
}

export function Field(props: TextInputProps) {
  const theme = useTheme();
  const [focused, setFocused] = useState(false);
  return (
    <TextInput
      placeholderTextColor={theme.textMuted}
      selectionColor={theme.accent}
      cursorColor={theme.accent}
      {...props}
      onFocus={(e) => {
        setFocused(true);
        props.onFocus?.(e);
      }}
      onBlur={(e) => {
        setFocused(false);
        props.onBlur?.(e);
      }}
      style={[
        styles.input,
        { borderColor: focused ? theme.accent : 'transparent' },
        props.style,
      ]}
    />
  );
}

export function SideBadge({ side }: { side: 'BUY' | 'SELL' | 'HOLD' }) {
  const theme = useTheme();
  const [color, background, label] =
    side === 'BUY'
      ? [theme.buy, theme.buySoft, '매수']
      : side === 'SELL'
        ? [theme.sell, theme.sellSoft, '매도']
        : [theme.textMuted, theme.backgroundSelected, '관망'];
  return (
    <View style={[styles.badge, { backgroundColor: background }]}>
      <ThemedText type="smallBold" style={{ color }}>
        {label}
      </ThemedText>
    </View>
  );
}

export function ErrorText({ message }: { message: string | null }) {
  const theme = useTheme();
  if (!message) return null;
  return (
    <ThemedText type="small" style={{ color: theme.bad }}>
      {message}
    </ThemedText>
  );
}

/** On/off switch in the app's accent color. */
export function Toggle(props: SwitchProps) {
  const theme = useTheme();
  return (
    <Switch
      trackColor={{ false: theme.backgroundSelected, true: theme.accent }}
      thumbColor={theme.text}
      ios_backgroundColor={theme.backgroundSelected}
      // react-native-web colors the "on" thumb separately.
      {...({ activeThumbColor: theme.text } as object)}
      {...props}
    />
  );
}

/** Selectable pill, like the web dashboard's segmented buttons. */
export function Chip({
  label,
  selected,
  onPress,
}: {
  label: string;
  selected: boolean;
  onPress: () => void;
}) {
  const theme = useTheme();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ selected }}
      onPress={onPress}
      style={({ pressed }) => [
        styles.chip,
        {
          backgroundColor: selected ? theme.accentSoft : theme.backgroundRecessed,
          borderColor: selected ? theme.borderStrong : 'transparent',
          transform: [{ scale: pressed ? 0.97 : 1 }],
        },
      ]}>
      <ThemedText
        type={selected ? 'smallBold' : 'small'}
        style={{ color: selected ? theme.accentText : theme.textMuted }}>
        {label}
      </ThemedText>
    </Pressable>
  );
}

/** Thin line between rows inside a card. */
export function Divider() {
  return <View style={styles.divider} />;
}

export function formatNumber(value: number, digits = 0) {
  return value.toLocaleString('ko-KR', { maximumFractionDigits: digits });
}

const c = Colors.dark;

const styles = StyleSheet.create({
  card: {
    borderRadius: Radius.card,
    padding: Spacing.four - 4,
    gap: Spacing.two,
    backgroundColor: c.backgroundElement,
    borderWidth: 1,
    borderColor: c.border,
  },
  button: {
    minHeight: 52,
    borderRadius: Radius.field,
    paddingHorizontal: Spacing.three,
    alignItems: 'center',
    justifyContent: 'center',
  },
  softButton: { borderWidth: 1, borderColor: c.borderStrong },
  plainButton: { minHeight: 44, paddingHorizontal: Spacing.two },
  input: {
    minHeight: 52,
    borderRadius: Radius.field,
    borderWidth: 2,
    paddingHorizontal: 14,
    paddingVertical: 12,
    fontSize: 16,
    color: c.text,
    backgroundColor: c.backgroundSelected,
  },
  badge: {
    minWidth: 48,
    height: 28,
    borderRadius: Radius.small,
    paddingHorizontal: Spacing.two,
    alignItems: 'center',
    justifyContent: 'center',
    alignSelf: 'center',
  },
  chip: {
    minHeight: 36,
    borderRadius: 12,
    borderWidth: 1,
    paddingHorizontal: 12,
    justifyContent: 'center',
  },
  divider: { height: 1, backgroundColor: c.border },
});
