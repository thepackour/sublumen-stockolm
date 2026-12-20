import { StyleSheet, View } from 'react-native';

import { ThemedText } from '@/components/themed-text';
import { formatNumber } from '@/components/ui';
import { Colors, Spacing } from '@/constants/theme';

const MAX_BARS = 90;
const HEIGHT = 120;

/** Closing prices as thin columns (no chart library needed). */
export function PriceChart({ points }: { points: { date: string; close: number }[] }) {
  if (points.length < 2) {
    return (
      <ThemedText type="small" themeColor="textSecondary">
        차트 자료가 없습니다.
      </ThemedText>
    );
  }
  const step = Math.ceil(points.length / MAX_BARS);
  const bars = points.filter((_, i) => (points.length - 1 - i) % step === 0);
  const closes = bars.map((p) => p.close);
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const range = max - min || 1;
  const up = closes[closes.length - 1] >= closes[0];
  const color = up ? Colors.dark.buy : Colors.dark.sell;

  return (
    <View style={{ gap: Spacing.one }}>
      <View style={styles.row}>
        <ThemedText type="small" themeColor="textMuted">
          최고 {formatNumber(max)}
        </ThemedText>
      </View>
      <View style={styles.plot} accessibilityLabel={`최근 ${points.length}거래일 종가 차트`}>
        {bars.map((p, i) => (
          <View
            key={p.date}
            style={{
              flex: 1,
              height: 6 + ((p.close - min) / range) * (HEIGHT - 6),
              backgroundColor: color,
              opacity: i === bars.length - 1 ? 1 : 0.55,
              borderTopLeftRadius: 2,
              borderTopRightRadius: 2,
            }}
          />
        ))}
      </View>
      <View style={styles.row}>
        <ThemedText type="small" themeColor="textMuted">
          최저 {formatNumber(min)}
        </ThemedText>
        <ThemedText type="small" themeColor="textMuted">
          {bars[0].date} ~ {bars[bars.length - 1].date}
        </ThemedText>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  plot: { height: HEIGHT, flexDirection: 'row', alignItems: 'flex-end', gap: 1 },
  row: { flexDirection: 'row', justifyContent: 'space-between' },
});
