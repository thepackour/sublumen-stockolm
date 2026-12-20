import { useState } from 'react';
import { Pressable, StyleSheet, View } from 'react-native';

import { Screen } from '@/components/screen';
import { ThemedText } from '@/components/themed-text';
import { BUY_COLOR, Button, Card, ErrorText, Field, SELL_COLOR, SideBadge, formatNumber } from '@/components/ui';
import { Spacing } from '@/constants/theme';
import {
  api,
  type StockPrice,
  type StockSearchItem,
  type TechnicalAnalysisResult,
} from '@/lib/api';
import { useToken } from '@/lib/auth';

const STRATEGIES = ['sma_crossover', 'rsi_rebound', 'bollinger_rebound'];

export default function AnalysisScreen() {
  const token = useToken();
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<StockSearchItem[]>([]);
  const [selected, setSelected] = useState<StockSearchItem | null>(null);
  const [price, setPrice] = useState<StockPrice | null>(null);
  const [analyses, setAnalyses] = useState<TechnicalAnalysisResult[]>([]);
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState<string | null>(null);
  const [busy, setBusy] = useState<'search' | 'detail' | 'chat' | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async (kind: 'search' | 'detail' | 'chat', task: () => Promise<void>) => {
    setBusy(kind);
    setError(null);
    try {
      await task();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const search = () =>
    run('search', async () => {
      setResults(await api.searchStocks(token, query.trim()));
    });

  const open = (stock: StockSearchItem) =>
    run('detail', async () => {
      setSelected(stock);
      setResults([]);
      setPrice(await api.stockPrice(token, stock.symbol));
      const settled = await Promise.allSettled(STRATEGIES.map((s) => api.analyze(token, stock.symbol, s)));
      setAnalyses(
        settled.flatMap((r) => (r.status === 'fulfilled' ? [r.value] : [])),
      );
    });

  const ask = () =>
    run('chat', async () => {
      setAnswer((await api.chat(token, question.trim())).answer);
    });

  return (
    <Screen title="분석">
      <View style={styles.row}>
        <Field
          style={{ flex: 1 }}
          placeholder="종목명 또는 코드"
          value={query}
          onChangeText={setQuery}
          onSubmitEditing={search}
          returnKeyType="search"
        />
        <Button title="검색" onPress={search} loading={busy === 'search'} disabled={!query.trim()} />
      </View>
      <ErrorText message={error} />

      {results.map((stock) => (
        <Pressable key={`${stock.market}-${stock.symbol}`} onPress={() => void open(stock)}>
          <Card>
            <ThemedText type="smallBold">
              {stock.name} ({stock.symbol})
            </ThemedText>
            <ThemedText type="small" themeColor="textSecondary">
              {stock.market}
            </ThemedText>
          </Card>
        </Pressable>
      ))}

      {selected && (
        <Card>
          <ThemedText type="smallBold">
            {selected.name} ({selected.symbol})
          </ThemedText>
          {busy === 'detail' && <ThemedText type="small">불러오는 중…</ThemedText>}
          {price && (
            <ThemedText>
              {price.date} 종가 {formatNumber(price.close, 2)}{' '}
              <ThemedText style={{ color: price.change >= 0 ? BUY_COLOR : SELL_COLOR }}>
                {price.change >= 0 ? '+' : ''}
                {price.change}%
              </ThemedText>
            </ThemedText>
          )}
          {analyses.map((a) => (
            <View key={a.strategy} style={styles.analysis}>
              <SideBadge side={a.latest.signal} />
              <View style={{ flex: 1 }}>
                <ThemedText type="small">{a.strategy_display_name}</ThemedText>
                <ThemedText type="small" themeColor="textSecondary">
                  {a.latest.reason}
                </ThemedText>
              </View>
            </View>
          ))}
          <ThemedText type="small" themeColor="textSecondary">
            기술적 지표는 참고자료이며 수익을 보장하지 않습니다.
          </ThemedText>
        </Card>
      )}

      <Card>
        <ThemedText type="smallBold">AI에게 묻기</ThemedText>
        <Field
          placeholder="예: 삼성전자 최근 뉴스 요약해 줘"
          value={question}
          onChangeText={setQuestion}
          multiline
        />
        <Button title="질문" onPress={ask} loading={busy === 'chat'} disabled={!question.trim()} />
        {answer && <ThemedText>{answer}</ThemedText>}
      </Card>
    </Screen>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', gap: Spacing.two, alignItems: 'center' },
  analysis: { flexDirection: 'row', gap: Spacing.two, alignItems: 'flex-start' },
});
