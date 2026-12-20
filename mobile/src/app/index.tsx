import { useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { Alert, StyleSheet, View } from 'react-native';

import { Screen } from '@/components/screen';
import { StrategiesSection } from '@/components/strategies-section';
import { ThemedText } from '@/components/themed-text';
import { Button, Card, ErrorText, SideBadge, Toggle, formatNumber } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import { api, type Signal, type TradingStatus } from '@/lib/api';
import { useAuth, useToken } from '@/lib/auth';
import { registerForPush } from '@/lib/push';

const MODE_LABEL: Record<string, string> = {
  SIGNAL_ONLY: '1단계 · 신호 알림만 (주문은 직접)',
  APPROVAL: '2단계 · 앱에서 승인하면 주문',
  PAPER_AUTO: '3단계 · 모의투자 자동',
  LIVE_AUTO: '4단계 · 실전 소액 자동',
};

export default function DashboardScreen() {
  const token = useToken();
  const { signOut } = useAuth();
  const [status, setStatus] = useState<TradingStatus | null>(null);
  const [recent, setRecent] = useState<Signal[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pushNote, setPushNote] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextStatus, signals] = await Promise.all([api.status(token), api.signals(token, 3)]);
      setStatus(nextStatus);
      setRecent(signals);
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

  const toggleKillSwitch = (on: boolean) => {
    const apply = async () => {
      try {
        await api.setKillSwitch(token, on);
        await load();
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    };
    if (on) {
      Alert.alert('긴급 정지', '모든 신호 계산과 알림을 멈춥니다. 계속할까요?', [
        { text: '취소', style: 'cancel' },
        { text: '정지', style: 'destructive', onPress: () => void apply() },
      ]);
    } else {
      void apply();
    }
  };

  const testPush = async () => {
    setPushNote(null);
    const setup = await registerForPush(token);
    if (!setup.ok) {
      setPushNote(setup.reason);
      return;
    }
    try {
      const result = await api.testPush(token);
      setPushNote(result.sent ? '테스트 알림을 보냈습니다.' : '보내지 못했습니다. 서버 로그를 확인해 주세요.');
    } catch (e) {
      setPushNote(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <Screen
      title="대시보드"
      refreshing={loading}
      onRefresh={() => {
        setRefreshKey((k) => k + 1);
        void load();
      }}>
      <ErrorText message={error} />

      <Card>
        <ThemedText type="smallBold">자동매매 상태</ThemedText>
        <ThemedText>{status ? (MODE_LABEL[status.automation_mode] ?? status.automation_mode) : '-'}</ThemedText>
        <ThemedText type="small" themeColor="textSecondary">
          서버 작업(worker): {status ? (status.worker_alive ? '정상' : '응답 없음') : '-'}
        </ThemedText>
        <View style={styles.row}>
          <View style={{ flex: 1 }}>
            <ThemedText type="smallBold" themeColor="bad">
              긴급 정지
            </ThemedText>
            <ThemedText type="small" themeColor="textSecondary">
              켜면 신호 계산·알림(이후 단계에선 주문)이 모두 멈춥니다.
            </ThemedText>
          </View>
          <Toggle
            value={status?.kill_switch ?? false}
            onValueChange={toggleKillSwitch}
            disabled={!status}
          />
        </View>
      </Card>

      <Card>
        <ThemedText type="smallBold">계좌</ThemedText>
        <ThemedText type="small" themeColor="textSecondary">
          잔고·보유 종목·오늘 손익은 증권사 연동(2단계) 후에 표시됩니다.
        </ThemedText>
      </Card>

      <Card>
        <ThemedText type="smallBold">최근 신호</ThemedText>
        {recent.length === 0 && (
          <ThemedText type="small" themeColor="textSecondary">
            아직 신호가 없습니다. 아래 전략에서 전략과 종목을 등록하면 평일 장 마감 뒤(16:10)에 계산합니다.
          </ThemedText>
        )}
        {recent.map((signal) => (
          <View key={signal.id} style={styles.row}>
            <SideBadge side={signal.side} />
            <ThemedText style={{ flex: 1 }}>{signal.symbol}</ThemedText>
            <ThemedText type="small" themeColor="textSecondary">
              {signal.signal_date} · {formatNumber(signal.close_price)}
            </ThemedText>
          </View>
        ))}
      </Card>

      {/* Pull-to-refresh remounts the section so it reloads. */}
      <StrategiesSection key={refreshKey} />

      <Button title="테스트 알림 보내기" onPress={testPush} />
      {pushNote && (
        <ThemedText type="small" themeColor="textSecondary">
          {pushNote}
        </ThemedText>
      )}
      <Button title="로그아웃" tone="plain" onPress={() => void signOut()} />
    </Screen>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
});
