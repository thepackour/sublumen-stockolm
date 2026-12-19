import { useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { Pressable, StyleSheet, Switch, View } from 'react-native';

import { Screen } from '@/components/screen';
import { ThemedText } from '@/components/themed-text';
import { ThemedView } from '@/components/themed-view';
import { Button, Card, ErrorText, Field } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import { api, type StrategyConfig, type StrategyMeta } from '@/lib/api';
import { useToken } from '@/lib/auth';

export default function StrategiesScreen() {
  const token = useToken();
  const [configs, setConfigs] = useState<StrategyConfig[]>([]);
  const [metas, setMetas] = useState<StrategyMeta[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState('');
  const [strategy, setStrategy] = useState('sma_crossover');
  const [symbols, setSymbols] = useState('');
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextConfigs, nextMetas] = await Promise.all([
        api.strategyConfigs(token),
        api.strategies(),
      ]);
      setConfigs(nextConfigs);
      setMetas(nextMetas);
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

  const displayName = (key: string) => metas.find((m) => m.name === key)?.display_name ?? key;

  const create = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.createStrategyConfig(token, {
        name: name.trim() || displayName(strategy),
        strategy,
        symbols: symbols
          .split(/[\s,]+/)
          .map((s) => s.trim())
          .filter(Boolean),
      });
      setName('');
      setSymbols('');
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const toggle = async (config: StrategyConfig, enabled: boolean) => {
    try {
      await api.updateStrategyConfig(token, config.id, { enabled });
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const remove = async (config: StrategyConfig) => {
    try {
      await api.deleteStrategyConfig(token, config.id);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <Screen title="전략" refreshing={loading} onRefresh={load}>
      <ThemedText type="small" themeColor="textSecondary">
        켜 둔 전략은 평일 장 마감 뒤 일봉으로 계산되고, 매수·매도 신호가 나오면 알림이 옵니다.
      </ThemedText>
      <ErrorText message={error} />

      {configs.map((config) => (
        <Card key={config.id}>
          <View style={styles.row}>
            <View style={{ flex: 1 }}>
              <ThemedText type="smallBold">{config.name}</ThemedText>
              <ThemedText type="small" themeColor="textSecondary">
                {displayName(config.strategy)} ·{' '}
                {Object.entries(config.parameters)
                  .map(([k, v]) => `${k}=${v}`)
                  .join(', ')}
              </ThemedText>
            </View>
            <Switch value={config.enabled} onValueChange={(v) => void toggle(config, v)} />
          </View>
          <ThemedText type="small">종목: {config.symbols.join(', ')}</ThemedText>
          <Button title="삭제" tone="plain" onPress={() => void remove(config)} />
        </Card>
      ))}

      <Card>
        <ThemedText type="smallBold">새 전략 추가</ThemedText>
        <View style={styles.chips}>
          {metas.map((meta) => (
            <Pressable key={meta.name} onPress={() => setStrategy(meta.name)}>
              <ThemedView
                type={strategy === meta.name ? 'backgroundSelected' : 'background'}
                style={styles.chip}>
                <ThemedText type="small">{meta.display_name}</ThemedText>
              </ThemedView>
            </Pressable>
          ))}
        </View>
        <ThemedText type="small" themeColor="textSecondary">
          {metas.find((m) => m.name === strategy)?.description}
        </ThemedText>
        <Field placeholder="이름 (선택)" value={name} onChangeText={setName} />
        <Field
          placeholder="종목 코드, 쉼표로 구분 (예: 005930, 000660)"
          autoCapitalize="characters"
          value={symbols}
          onChangeText={setSymbols}
        />
        <Button title="추가" onPress={create} loading={saving} disabled={!symbols.trim()} />
        <ThemedText type="small" themeColor="textSecondary">
          파라미터는 기본값으로 저장됩니다. 바꾸기 전에 분석 탭이나 웹의 백테스트로 먼저 확인해 보세요.
        </ThemedText>
      </Card>
    </Screen>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: Spacing.two },
  chip: { borderRadius: Spacing.three, paddingHorizontal: Spacing.three, paddingVertical: Spacing.one },
});
