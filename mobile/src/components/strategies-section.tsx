import { router, useFocusEffect, useLocalSearchParams } from 'expo-router';
import { useCallback, useState } from 'react';
import { KeyboardAvoidingView, Modal, Platform, Pressable, StyleSheet, View } from 'react-native';

import { StrategyMaker } from '@/components/strategy-maker';
import { ThemedText } from '@/components/themed-text';
import { Button, Card, Chip, ErrorText, Field, Toggle } from '@/components/ui';
import { IconButton } from '@/components/icon-button';
import { Colors, MaxContentWidth, Spacing } from '@/constants/theme';
import { api, type StrategyConfig, type StrategyMeta } from '@/lib/api';
import { useToken } from '@/lib/auth';

/** Strategy list and "add strategy" form, shown on the dashboard. */
export function StrategiesSection() {
  const token = useToken();
  const [configs, setConfigs] = useState<StrategyConfig[]>([]);
  const [metas, setMetas] = useState<StrategyMeta[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState('');
  const [strategy, setStrategy] = useState('sma_crossover');
  const [symbols, setSymbols] = useState('');
  const [adding, setAdding] = useState(false);
  const [saving, setSaving] = useState(false);
  const [making, setMaking] = useState(false);

  // Set when opened from a "strategies are ready" notification.
  const { ideaId } = useLocalSearchParams<{ ideaId?: string }>();
  const closeMaker = () => {
    setMaking(false);
    if (ideaId) router.setParams({ ideaId: undefined });
  };

  const load = useCallback(async () => {
    setError(null);
    try {
      const [nextConfigs, nextMetas] = await Promise.all([api.strategyConfigs(token), api.strategies(token)]);
      setConfigs(nextConfigs);
      setMetas(nextMetas);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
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
      setAdding(false);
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
    <>
      <View style={styles.sectionHeader}>
        <ThemedText type="smallBold" style={{ fontSize: 18 }}>
          전략
        </ThemedText>
        <ThemedText type="small" themeColor="textSecondary">
          켜 둔 전략은 평일 장 마감 뒤 일봉으로 계산되고, 매수·매도 신호가 나오면 알림이 옵니다.
        </ThemedText>
      </View>
      <ErrorText message={error} />

      {configs.map((config) => (
        <Card key={config.id}>
          <View style={styles.row}>
            <View style={{ flex: 1 }}>
              <ThemedText type="smallBold">{config.name}</ThemedText>
              {config.rule_text ? (
                <>
                  <ThemedText type="small" themeColor="textSecondary">
                    살 때: {config.rule_text.buy.join(' + ')}
                  </ThemedText>
                  <ThemedText type="small" themeColor="textSecondary">
                    팔 때: {config.rule_text.sell.join(' 또는 ')}
                  </ThemedText>
                </>
              ) : (
                <ThemedText type="small" themeColor="textSecondary">
                  {displayName(config.strategy)} ·{' '}
                  {Object.entries(config.parameters)
                    .map(([k, v]) => `${k}=${v}`)
                    .join(', ')}
                </ThemedText>
              )}
            </View>
            <Toggle value={config.enabled} onValueChange={(v) => void toggle(config, v)} />
          </View>
          <ThemedText type="small">종목: {config.symbols.join(', ')}</ThemedText>
          <Button title="삭제" tone="plain" onPress={() => void remove(config)} />
        </Card>
      ))}

      <Button title="AI로 전략 만들기" onPress={() => setMaking(true)} />
      <Button title="직접 전략 추가" tone="soft" onPress={() => setAdding(true)} />

      {(making || !!ideaId) && <StrategyMaker onClose={closeMaker} onAdopted={() => void load()} />}

      <Modal
        visible={adding}
        transparent
        animationType="fade"
        statusBarTranslucent
        onRequestClose={() => setAdding(false)}>
        <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : 'height'} style={styles.backdrop}>
          <Pressable
            style={StyleSheet.absoluteFill}
            accessibilityLabel="닫기"
            onPress={() => setAdding(false)}
          />
          <Card style={styles.dialog}>
            <View style={styles.row}>
              <ThemedText type="smallBold" style={{ flex: 1, fontSize: 18 }}>
                직접 전략 추가
              </ThemedText>
              <IconButton icon="close" label="닫기" onPress={() => setAdding(false)} size={36} />
            </View>
            <View style={styles.chips}>
              {metas.map((meta) => (
                <Chip
                  key={meta.name}
                  label={meta.display_name}
                  selected={strategy === meta.name}
                  onPress={() => setStrategy(meta.name)}
                />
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
              파라미터는 기본값으로 저장됩니다. 바꾸기 전에 분석 탭에서 종목을 먼저 살펴보세요.
            </ThemedText>
            <ErrorText message={adding ? error : null} />
          </Card>
        </KeyboardAvoidingView>
      </Modal>
    </>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
  sectionHeader: { gap: Spacing.one, paddingHorizontal: Spacing.one, marginTop: Spacing.two },
  backdrop: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    padding: Spacing.three,
    backgroundColor: 'rgba(8, 5, 3, 0.72)',
  },
  dialog: {
    width: '100%',
    maxWidth: MaxContentWidth / 1.6,
    gap: Spacing.three,
    backgroundColor: Colors.dark.backgroundElement,
    borderColor: Colors.dark.borderStrong,
  },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: Spacing.two },
});
