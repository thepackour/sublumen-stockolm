import { router, useFocusEffect, useLocalSearchParams } from 'expo-router';
import * as WebBrowser from 'expo-web-browser';
import { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, View } from 'react-native';

import { IconButton } from '@/components/icon-button';
import { PriceChart } from '@/components/price-chart';
import { Screen } from '@/components/screen';
import { ThemedText } from '@/components/themed-text';
import { BUY_COLOR, Button, Card, Divider, ErrorText, Field, SELL_COLOR, formatNumber } from '@/components/ui';
import { Colors, Radius, Spacing } from '@/constants/theme';
import {
  api,
  type AnalysisCardData,
  type AnalysisTone,
  type ChatTurn,
  type StockAnalysis,
  type StockOverview,
  type StockSearchItem,
} from '@/lib/api';
import { useToken } from '@/lib/auth';

type Stock = { symbol: string; name: string };

const POLL_MS = 4000;

const TONE_COLOR: Record<AnalysisTone, string> = {
  good: Colors.dark.ok,
  neutral: Colors.dark.warn,
  bad: Colors.dark.bad,
};

function message(e: unknown) {
  return e instanceof Error ? e.message : String(e);
}

const CURRENCY_LABEL: Record<string, string> = { USD: '달러', EUR: '유로', JPY: '엔', CNY: '위안' };

function formatAmount(value: number | null, currency = 'KRW') {
  if (value === null) return '-';
  const abs = Math.abs(value);
  const unit = currency === 'KRW' ? '' : ` ${CURRENCY_LABEL[currency] ?? currency}`;
  if (abs >= 1e12) return `${formatNumber(value / 1e12, 1)}조${unit}`;
  // 1억 dollars is a lot: keep the decimals.
  if (abs >= 1e8) return `${formatNumber(value / 1e8, unit && abs < 1e10 ? 2 : 0)}억${unit}`;
  return `${formatNumber(value)}${unit}`;
}

function formatTime(iso: string | null) {
  if (!iso) return '';
  const d = new Date(iso);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(
    d.getMinutes(),
  ).padStart(2, '0')}`;
}

export default function AnalysisScreen() {
  const token = useToken();
  const params = useLocalSearchParams<{ analysisId?: string }>();

  const [query, setQuery] = useState('');
  const [results, setResults] = useState<StockSearchItem[] | null>(null);
  const [saved, setSaved] = useState<StockAnalysis[]>([]);
  const [stock, setStock] = useState<Stock | null>(null);
  const [overview, setOverview] = useState<StockOverview | null>(null);
  const [analysis, setAnalysis] = useState<StockAnalysis | null>(null);
  const [busy, setBusy] = useState<'home' | 'search' | 'stock' | 'start' | null>(null);
  const [error, setError] = useState<string | null>(null);

  // ---- home: saved analyses as 2x2 cards ----
  const loadSaved = useCallback(async () => {
    setBusy('home');
    setError(null);
    try {
      setSaved(await api.analyses(token));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(null);
    }
  }, [token]);

  useFocusEffect(
    useCallback(() => {
      if (!stock) void loadSaved();
    }, [stock, loadSaved]),
  );

  // ---- search ----
  const search = async () => {
    const q = query.trim();
    if (!q) return;
    setBusy('search');
    setError(null);
    setStock(null);
    try {
      setResults(await api.searchStocks(token, q));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(null);
    }
  };

  // ---- stock page ----
  const openStock = useCallback(
    async (next: Stock, known?: StockAnalysis) => {
      setStock(next);
      setResults(null);
      setOverview(null);
      setAnalysis(known ?? null);
      setBusy('stock');
      setError(null);
      try {
        const [nextOverview, existing] = await Promise.all([
          api.stockOverview(token, next.symbol),
          known ? Promise.resolve([]) : api.analyses(token, next.symbol),
        ]);
        setOverview(nextOverview);
        // Show a run in progress right away; a saved result loads when the button is pressed.
        const running = existing.find((a) => a.status === 'RUNNING');
        if (running) setAnalysis(running);
      } catch (e) {
        setError(message(e));
      } finally {
        setBusy(null);
      }
    },
    [token],
  );

  const goHome = () => {
    setStock(null);
    setOverview(null);
    setAnalysis(null);
    setResults(null);
    setQuery('');
    void loadSaved();
  };

  // Opened from an "analysis done" notification.
  useEffect(() => {
    const id = Number(params.analysisId);
    if (!id) return;
    router.setParams({ analysisId: undefined });
    void (async () => {
      try {
        const found = await api.analysis(token, id);
        await openStock({ symbol: found.symbol, name: found.name }, found);
      } catch (e) {
        setError(message(e));
      }
    })();
  }, [params.analysisId, token, openStock]);

  const startAnalysis = async () => {
    if (!stock) return;
    setBusy('start');
    setError(null);
    try {
      setAnalysis(await api.startAnalysis(token, stock.symbol));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(null);
    }
  };

  // While the agent works, check back every few seconds.
  const runningId = analysis?.status === 'RUNNING' ? analysis.id : null;
  useEffect(() => {
    if (runningId === null) return;
    const timer = setInterval(async () => {
      try {
        const next = await api.analysis(token, runningId);
        if (next.status !== 'RUNNING') setAnalysis(next);
      } catch {
        // keep polling; the next try may work
      }
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [runningId, token]);

  const refresh = stock ? () => void openStock(stock, analysis ?? undefined) : loadSaved;

  return (
    <Screen title="분석" refreshing={busy === 'home' || busy === 'stock'} onRefresh={refresh}>
      <View style={styles.row}>
        <Field
          style={{ flex: 1 }}
          placeholder="종목명 또는 코드"
          value={query}
          onChangeText={(text) => {
            setQuery(text);
            if (!text.trim() && results) setResults(null);
          }}
          onSubmitEditing={search}
          returnKeyType="search"
        />
        {busy === 'search' ? (
          <View style={styles.iconSlot}>
            <ActivityIndicator color={Colors.dark.accent} />
          </View>
        ) : (
          <IconButton icon="search" label="검색" onPress={search} disabled={!query.trim()} size={52} />
        )}
      </View>
      <ErrorText message={error} />

      {results && (
        <SearchResults
          results={results}
          onPick={(s) => void openStock({ symbol: s.symbol, name: s.name })}
        />
      )}

      {!results && !stock && (
        <SavedGrid saved={saved} loading={busy === 'home'} onOpen={(a) => void openStock(a, a)} />
      )}

      {!results && stock && (
        <>
          <View style={styles.row}>
            <IconButton icon="back" label="분석한 종목으로 돌아가기" onPress={goHome} size={40} />
            <View style={{ flex: 1 }}>
              <ThemedText type="smallBold" style={{ fontSize: 18 }}>
                {stock.name}
              </ThemedText>
              <ThemedText type="small" themeColor="textMuted">
                {stock.symbol}
                {overview ? ` · ${overview.market}` : ''}
              </ThemedText>
            </View>
          </View>

          <PriceCard symbol={stock.symbol} overview={overview} />

          <DeepAnalysis
            key={analysis?.id ?? 'none'}
            analysis={analysis}
            starting={busy === 'start'}
            onStart={startAnalysis}
          />

          {overview && <FinancialsCard overview={overview} />}
          {overview && <NewsCard overview={overview} />}
        </>
      )}
    </Screen>
  );
}

// ---------------------------------------------------------------------------

function SearchResults({
  results,
  onPick,
}: {
  results: StockSearchItem[];
  onPick: (stock: StockSearchItem) => void;
}) {
  if (results.length === 0) {
    return (
      <ThemedText type="small" themeColor="textSecondary">
        찾는 종목이 없습니다.
      </ThemedText>
    );
  }
  return (
    <Card style={{ gap: 0, paddingVertical: Spacing.one }}>
      {results.map((s, i) => (
        <View key={`${s.market}-${s.symbol}`}>
          {i > 0 && <Divider />}
          <Pressable
            onPress={() => onPick(s)}
            style={({ pressed }) => [styles.resultRow, pressed && { opacity: 0.6 }]}>
            <ThemedText style={{ flex: 1 }}>{s.name}</ThemedText>
            <ThemedText type="small" themeColor="textMuted">
              {s.symbol} · {s.market}
            </ThemedText>
          </Pressable>
        </View>
      ))}
    </Card>
  );
}

function SavedGrid({
  saved,
  loading,
  onOpen,
}: {
  saved: StockAnalysis[];
  loading: boolean;
  onOpen: (analysis: StockAnalysis) => void;
}) {
  if (saved.length === 0) {
    return loading ? null : (
      <Card>
        <ThemedText type="smallBold">아직 분석한 종목이 없어요</ThemedText>
        <ThemedText type="small" themeColor="textSecondary">
          종목을 검색한 뒤 분석 버튼을 누르면, 분석 에이전트가 차트·재무·뉴스를 모아 정리해 드려요.
        </ThemedText>
      </Card>
    );
  }
  return (
    <>
      <ThemedText type="smallBold" style={styles.sectionTitle}>
        에이전트가 분석한 종목
      </ThemedText>
      <View style={styles.grid}>
        {saved.map((a) => {
          const overall = a.cards?.[0];
          return (
            <Pressable
              key={a.id}
              onPress={() => onOpen(a)}
              style={({ pressed }) => [styles.gridItem, pressed && { opacity: 0.7 }]}>
              <Card style={styles.gridCard}>
                <ThemedText type="smallBold" numberOfLines={1}>
                  {a.name}
                </ThemedText>
                {overall && (
                  <ThemedText type="smallBold" style={{ color: TONE_COLOR[overall.tone], fontSize: 18 }}>
                    {overall.label}
                  </ThemedText>
                )}
                <ThemedText type="small" themeColor="textSecondary" numberOfLines={3}>
                  {overall?.summary}
                </ThemedText>
                <ThemedText type="small" themeColor="textMuted">
                  {formatTime(a.finished_at)}
                  {a.valid ? '' : ' · 지난 분석'}
                </ThemedText>
              </Card>
            </Pressable>
          );
        })}
      </View>
    </>
  );
}

function PriceCard({ symbol, overview }: { symbol: string; overview: StockOverview | null }) {
  const latest = overview?.latest;
  return (
    <Card>
      {!overview ? null : latest ? (
        <View style={styles.priceRow}>
          <ThemedText type="subtitle">{formatNumber(latest.close, 2)}</ThemedText>
          <ThemedText type="smallBold" style={{ color: latest.change >= 0 ? BUY_COLOR : SELL_COLOR }}>
            {latest.change >= 0 ? '+' : ''}
            {latest.change}%
          </ThemedText>
          <ThemedText type="small" themeColor="textMuted" style={{ marginLeft: 'auto' }}>
            {latest.date} 종가
          </ThemedText>
        </View>
      ) : (
        <ThemedText type="small" themeColor="textSecondary">
          주가를 불러오지 못했습니다.
        </ThemedText>
      )}
      <PriceChart symbol={symbol} />
    </Card>
  );
}

function AnalysisGrid({ cards }: { cards: AnalysisCardData[] }) {
  return (
    <View style={styles.grid}>
      {cards.map((card) => (
        <View key={card.key} style={[styles.gridItem, styles.innerCard]}>
          <ThemedText type="small" themeColor="textMuted">
            {card.title}
          </ThemedText>
          <ThemedText type="smallBold" style={{ color: TONE_COLOR[card.tone], fontSize: 17 }}>
            {card.label}
          </ThemedText>
          <ThemedText type="small" themeColor="textSecondary">
            {card.summary}
          </ThemedText>
        </View>
      ))}
    </View>
  );
}

function DeepAnalysis({
  analysis,
  starting,
  onStart,
}: {
  analysis: StockAnalysis | null;
  starting: boolean;
  onStart: () => void;
}) {
  const [chatOpen, setChatOpen] = useState(false);

  if (analysis?.status === 'RUNNING') {
    return (
      <Card style={styles.running}>
        <ActivityIndicator color={Colors.dark.accent} />
        <ThemedText type="smallBold">분석중입니다...</ThemedText>
        <ThemedText type="small" themeColor="textSecondary" style={{ textAlign: 'center' }}>
          에이전트가 차트·재무·뉴스를 보고 있어요. 끝나면 알림으로 알려 드릴게요.
        </ThemedText>
      </Card>
    );
  }

  if (analysis?.status === 'DONE' && analysis.cards) {
    return (
      <>
        <AnalysisGrid cards={analysis.cards} />
        <Card>
          {(analysis.detail ?? '').split(/\n\s*\n/).map((paragraph, i) => (
            <ThemedText key={i} style={{ lineHeight: 25 }}>
              {paragraph.trim()}
            </ThemedText>
          ))}
          <View style={styles.detailFooter}>
            <ThemedText type="small" themeColor="textMuted" style={{ flex: 1 }}>
              {formatTime(analysis.finished_at)} 분석
              {analysis.valid ? ' · 다음 장 마감까지 이 결과를 다시 써요' : ' · 지난 분석'}
            </ThemedText>
            {!chatOpen && (
              <IconButton icon="chat" label="이 분석에 대해 추가 질문" tone="accent" onPress={() => setChatOpen(true)} />
            )}
          </View>
        </Card>
        {!analysis.valid && <Button title="다시 분석" onPress={onStart} loading={starting} />}
        {chatOpen && <AnalysisChat analysisId={analysis.id} onClose={() => setChatOpen(false)} />}
      </>
    );
  }

  return (
    <Card>
      {analysis?.status === 'FAILED' && (
        <ErrorText message="지난 분석을 끝내지 못했습니다. 다시 시도해 주세요." />
      )}
      <Button title="분석" onPress={onStart} loading={starting} />
      <ThemedText type="small" themeColor="textSecondary">
        분석 에이전트가 차트·재무·뉴스를 함께 보고 정리해요. 1~2분 걸리고, 끝나면 알림을 보내요.
      </ThemedText>
    </Card>
  );
}

function AnalysisChat({ analysisId, onClose }: { analysisId: number; onClose: () => void }) {
  const token = useToken();
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const send = async () => {
    const question = input.trim();
    if (!question || sending) return;
    const next: ChatTurn[] = [...turns, { role: 'user', content: question }];
    setTurns(next);
    setInput('');
    setSending(true);
    setError(null);
    try {
      const { answer } = await api.askAboutAnalysis(token, analysisId, next.slice(-20));
      setTurns([...next, { role: 'assistant', content: answer }]);
    } catch (e) {
      setError(message(e));
      setTurns(turns);
      setInput(question);
    } finally {
      setSending(false);
    }
  };

  return (
    <Card>
      <View style={styles.detailFooter}>
        <ThemedText type="smallBold" style={{ flex: 1 }}>
          추가 질문
        </ThemedText>
        <IconButton icon="close" label="추가 질문 닫기" onPress={onClose} size={36} />
      </View>
      {turns.length === 0 && (
        <ThemedText type="small" themeColor="textSecondary">
          예: 재무가 왜 주의로 나왔어? / 뉴스에서 중요한 건 뭐야?
        </ThemedText>
      )}
      {turns.map((turn, i) => (
        <View key={i} style={[styles.bubble, turn.role === 'user' ? styles.userBubble : styles.botBubble]}>
          <ThemedText type="small" style={{ color: turn.role === 'user' ? Colors.dark.onAccent : Colors.dark.text }}>
            {turn.content}
          </ThemedText>
        </View>
      ))}
      {sending && <ActivityIndicator color={Colors.dark.accent} style={{ alignSelf: 'flex-start' }} />}
      <ErrorText message={error} />
      <View style={styles.row}>
        <Field
          style={{ flex: 1 }}
          placeholder="질문을 입력하세요"
          value={input}
          onChangeText={setInput}
          onSubmitEditing={send}
          returnKeyType="send"
          multiline
        />
        <IconButton icon="send" label="보내기" tone="accent" onPress={send} disabled={!input.trim() || sending} />
      </View>
    </Card>
  );
}

function FinancialsCard({ overview }: { overview: StockOverview }) {
  const f = overview.financials;
  return (
    <Card>
      <ThemedText type="smallBold">재무 상태</ThemedText>
      {!f ? (
        <ThemedText type="small" themeColor="textSecondary">
          공시된 재무 자료를 찾지 못했습니다.
        </ThemedText>
      ) : (
        <>
          <ThemedText type="small" themeColor="textMuted">
            {f.basis ?? `${f.business_year}년 사업보고서`} · {f.statement} 기준 · 전년 대비
          </ThemedText>
          {f.accounts.map((a) => {
            const growth =
              a.current !== null && a.previous ? ((a.current - a.previous) / Math.abs(a.previous)) * 100 : null;
            return (
              <View key={a.name} style={styles.finRow}>
                <ThemedText type="small" themeColor="textSecondary" style={{ flex: 1 }}>
                  {a.name}
                </ThemedText>
                <ThemedText type="smallBold">{formatAmount(a.current, f.currency)}</ThemedText>
                <ThemedText
                  type="small"
                  style={[
                    styles.growth,
                    { color: growth === null ? Colors.dark.textMuted : growth >= 0 ? BUY_COLOR : SELL_COLOR },
                  ]}>
                  {growth === null ? '-' : `${growth >= 0 ? '+' : ''}${growth.toFixed(1)}%`}
                </ThemedText>
              </View>
            );
          })}
          {f.debt_ratio !== null && (
            <ThemedText type="small" themeColor="textSecondary">
              부채비율 {f.debt_ratio}% (빚이 자기 돈의 몇 %인지)
            </ThemedText>
          )}
        </>
      )}
    </Card>
  );
}

function NewsCard({ overview }: { overview: StockOverview }) {
  return (
    <Card>
      <ThemedText type="smallBold">관련 뉴스</ThemedText>
      {overview.news.length === 0 && (
        <ThemedText type="small" themeColor="textSecondary">
          최근 뉴스가 없습니다.
        </ThemedText>
      )}
      {overview.news.map((n, i) => (
        <View key={`${n.url}-${i}`}>
          {i > 0 && <Divider />}
          <Pressable
            disabled={!n.url}
            onPress={() => n.url && void WebBrowser.openBrowserAsync(n.url)}
            style={({ pressed }) => [styles.newsRow, pressed && { opacity: 0.6 }]}>
            <ThemedText type="small">{n.title}</ThemedText>
            {n.published_at && (
              <ThemedText type="small" themeColor="textMuted">
                {formatTime(n.published_at) || n.published_at}
              </ThemedText>
            )}
          </Pressable>
        </View>
      ))}
    </Card>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', gap: Spacing.two, alignItems: 'center' },
  iconSlot: { width: 52, height: 52, alignItems: 'center', justifyContent: 'center' },
  sectionTitle: { fontSize: 18, paddingHorizontal: Spacing.one },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: Spacing.two },
  gridItem: { width: '48.5%', flexGrow: 1 },
  gridCard: { flex: 1, minHeight: 150 },
  innerCard: {
    gap: Spacing.one,
    padding: Spacing.three,
    borderRadius: Radius.card,
    backgroundColor: Colors.dark.backgroundElement,
    borderWidth: 1,
    borderColor: Colors.dark.border,
  },
  resultRow: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two, paddingVertical: 14 },
  priceRow: { flexDirection: 'row', alignItems: 'baseline', gap: Spacing.two },
  running: { alignItems: 'center', paddingVertical: Spacing.four },
  detailFooter: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
  bubble: { borderRadius: Radius.field, paddingHorizontal: 14, paddingVertical: 10, maxWidth: '88%' },
  userBubble: { alignSelf: 'flex-end', backgroundColor: Colors.dark.accent },
  botBubble: { alignSelf: 'flex-start', backgroundColor: Colors.dark.backgroundSelected },
  finRow: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two },
  growth: { width: 64, textAlign: 'right' },
  newsRow: { gap: Spacing.half, paddingVertical: 10 },
});
