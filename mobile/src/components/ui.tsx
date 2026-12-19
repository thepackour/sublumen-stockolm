import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  TextInput,
  type TextInputProps,
  View,
  type ViewProps,
} from 'react-native';

import { ThemedText } from '@/components/themed-text';
import { ThemedView } from '@/components/themed-view';
import { Spacing } from '@/constants/theme';
import { useTheme } from '@/hooks/use-theme';

export const BUY_COLOR = '#D93025'; // 한국 증시 관례: 매수·상승은 빨강
export const SELL_COLOR = '#1A73E8'; // 매도·하락은 파랑

export function Card({ style, ...props }: ViewProps) {
  return <ThemedView type="backgroundElement" style={[styles.card, style]} {...props} />;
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
  tone?: 'primary' | 'danger' | 'plain';
}) {
  const background = tone === 'danger' ? '#C5221F' : tone === 'plain' ? 'transparent' : '#208AEF';
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      disabled={disabled || loading}
      style={({ pressed }) => [
        styles.button,
        { backgroundColor: background, opacity: disabled ? 0.5 : pressed ? 0.8 : 1 },
        tone === 'plain' && styles.plainButton,
      ]}>
      {loading ? (
        <ActivityIndicator color={tone === 'plain' ? undefined : '#fff'} />
      ) : (
        <ThemedText
          type="smallBold"
          style={tone === 'plain' ? undefined : { color: '#fff' }}>
          {title}
        </ThemedText>
      )}
    </Pressable>
  );
}

export function Field(props: TextInputProps) {
  const theme = useTheme();
  return (
    <TextInput
      placeholderTextColor={theme.textSecondary}
      {...props}
      style={[
        styles.input,
        { color: theme.text, backgroundColor: theme.background },
        props.style,
      ]}
    />
  );
}

export function SideBadge({ side }: { side: 'BUY' | 'SELL' | 'HOLD' }) {
  const color = side === 'BUY' ? BUY_COLOR : side === 'SELL' ? SELL_COLOR : '#808080';
  const label = side === 'BUY' ? '매수' : side === 'SELL' ? '매도' : '관망';
  return (
    <View style={[styles.badge, { backgroundColor: color }]}>
      <ThemedText type="smallBold" style={{ color: '#fff' }}>
        {label}
      </ThemedText>
    </View>
  );
}

export function ErrorText({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <ThemedText type="small" style={{ color: '#C5221F' }}>
      {message}
    </ThemedText>
  );
}

export function formatNumber(value: number, digits = 0) {
  return value.toLocaleString('ko-KR', { maximumFractionDigits: digits });
}

const styles = StyleSheet.create({
  card: { borderRadius: Spacing.three, padding: Spacing.three, gap: Spacing.two },
  button: {
    borderRadius: Spacing.two,
    paddingVertical: Spacing.two + 4,
    paddingHorizontal: Spacing.three,
    alignItems: 'center',
    justifyContent: 'center',
  },
  plainButton: { paddingHorizontal: Spacing.two },
  input: {
    borderRadius: Spacing.two,
    paddingVertical: Spacing.two + 2,
    paddingHorizontal: Spacing.three,
    fontSize: 16,
  },
  badge: {
    borderRadius: Spacing.one + 2,
    paddingHorizontal: Spacing.two,
    paddingVertical: Spacing.half,
    alignSelf: 'flex-start',
  },
});
