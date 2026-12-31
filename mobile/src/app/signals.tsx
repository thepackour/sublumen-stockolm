import { useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { StyleSheet, View } from 'react-native';

import { AgentOpinions } from '@/components/agent-opinions';
import { HubDecisions, PopularStocks } from '@/components/hub-decisions';
import { Screen } from '@/components/screen';
import { ThemedText } from '@/components/themed-text';
import { Card, ErrorText, SideBadge, formatNumber } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import { api, type HubDecision, type HubSummary, type PopularStock, type Signal } from '@/lib/api';
import { useToken } from '@/lib/auth';

const STATUS_LABEL: Record<string, string> = {
  NEW: '알림 전',
  NOTIFIED: '알림 보냄',
  APPROVED: '주문 승인',
  REJECTED: '거절됨',
  EXPIRED: '만료',
  REVIEWED: '허브가 검토함',
};

export default function SignalsScreen() {
  const token = useToken();
  const [signals, setSignals] = useState<Signal[]>([]);
  const [decisions, setDecisions] = useState<HubDecision[]>([]);
  const [summary, setSummary] = useState<HubSummary | null>(null);
  const [popular, setPopular] = useState<PopularStock[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextSignals, nextDecisions, nextPopular, nextSummary] = await Promise.all([
        api.signals(token),
        // Older servers have no hub yet.
        api.hubDecisions(token).catch(() => []),
        api.popularStocks(token).catch(() => []),
        api.hubSummary(token).catch(() => null),
      ]);
      setSignals(nextSignals);
      setDecisions(nextDecisions);
      setPopular(nextPopular);
      setSummary(nextSummary);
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
    <Screen title="신호" refreshing={loading} onRefresh={load}>
      <ThemedText type="small" themeColor="textSecondary">
        전략 신호는 허브가 참고하는 자료 중 하나입니다. 허브가 매수나 매도로 정하면 주문 탭에 승인 요청이 올라옵니다.
      </ThemedText>
      <ErrorText message={error} />
      <HubDecisions decisions={decisions} summary={summary} />
      <PopularStocks stocks={popular} />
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
          {/* The reason of a made strategy already lists its conditions. */}
          {signal.strategy !== 'custom_rule' && (
            <ThemedText type="small" themeColor="textSecondary">
              {Object.entries(signal.indicators)
                .map(([key, value]) => `${key} ${formatNumber(value, 2)}`)
                .join(' · ')}
            </ThemedText>
          )}
          <AgentOpinions opinions={signal.opinions} />
        </Card>
      ))}
    </Screen>
  );
}

const styles = StyleSheet.create({
  header: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
});
