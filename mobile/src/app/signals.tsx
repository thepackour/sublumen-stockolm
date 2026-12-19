import { useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { StyleSheet, View } from 'react-native';

import { Screen } from '@/components/screen';
import { ThemedText } from '@/components/themed-text';
import { Card, ErrorText, SideBadge, formatNumber } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import { api, type Signal } from '@/lib/api';
import { useToken } from '@/lib/auth';

const STATUS_LABEL: Record<string, string> = {
  NEW: '알림 전',
  NOTIFIED: '알림 보냄',
  APPROVED: '승인됨',
  REJECTED: '거절됨',
  EXPIRED: '만료',
};

export default function SignalsScreen() {
  const token = useToken();
  const [signals, setSignals] = useState<Signal[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setSignals(await api.signals(token));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [token]);

  useFocusEffect(
    useCallback(() => {
      void load();
    }, [load]),
  );

  return (
    <Screen title="신호함" refreshing={loading} onRefresh={load}>
      <ThemedText type="small" themeColor="textSecondary">
        1단계에서는 신호만 알려 드리고 주문은 하지 않습니다. 주문 여부는 직접 판단해 주세요.
      </ThemedText>
      <ErrorText message={error} />
      {!loading && signals.length === 0 && !error && (
        <ThemedText themeColor="textSecondary">아직 받은 신호가 없습니다.</ThemedText>
      )}
      {signals.map((signal) => (
        <Card key={signal.id}>
          <View style={styles.header}>
            <SideBadge side={signal.side} />
            <ThemedText type="smallBold" style={{ flex: 1 }}>
              {signal.symbol}
            </ThemedText>
            <ThemedText type="small" themeColor="textSecondary">
              {STATUS_LABEL[signal.status] ?? signal.status}
            </ThemedText>
          </View>
          <ThemedText>{signal.reason}</ThemedText>
          <ThemedText type="small" themeColor="textSecondary">
            {signal.signal_date} 종가 {formatNumber(signal.close_price)} · {signal.strategy_config_name ?? signal.strategy}
          </ThemedText>
          <ThemedText type="small" themeColor="textSecondary">
            {Object.entries(signal.indicators)
              .map(([key, value]) => `${key} ${formatNumber(value, 2)}`)
              .join(' · ')}
          </ThemedText>
        </Card>
      ))}
    </Screen>
  );
}

const styles = StyleSheet.create({
  header: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
});
