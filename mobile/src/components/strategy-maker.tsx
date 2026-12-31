import { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  View,
} from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';

import { IconButton } from '@/components/icon-button';
import { ThemedText } from '@/components/themed-text';
import { Button, Card, Chip, Divider, ErrorText, Field, formatNumber } from '@/components/ui';
import { Colors, MaxContentWidth, Spacing } from '@/constants/theme';
import {
  api,
  type StockSearchItem,
  type StrategyCandidate,
  type StrategyIdea,
  type TestResult,
} from '@/lib/api';
import { useToken } from '@/lib/auth';

type Stock = { symbol: string; name: string };

const POLL_MS = 4000;
const MAX_STOCKS = 5;
const EXAMPLES = [
  '많이 떨어졌다가 반등할 때 사고 싶어',
  '오르는 흐름을 따라가고, 꺾이면 바로 팔고 싶어',
  '거래량이 갑자기 늘면서 오를 때 사고 싶어',
];
const TONE_COLOR = { good: Colors.dark.ok, neutral: Colors.dark.warn, bad: Colors.dark.bad };

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));
const percent = (value: number) => `${value > 0 ? '+' : ''}${formatNumber(value, 1)}%`;
const month = (iso: string) => iso.slice(0, 7).replace('-', '.');

/** Full-screen flow: say what you want, wait, then pick one of the tested strategies. */
export function StrategyMaker({ onClose, onAdopted }: { onClose: () => void; onAdopted: () => void }) {
  const token = useToken();
  const [idea, setIdea] = useState<StrategyIdea | null>(null);
  const [writing, setWriting] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Show the last result again, so that closing the app loses nothing.
  const load = useCallback(async () => {
    setError(null);
    try {
      setIdea(await api.latestStrategyIdea(token));
      setLoaded(true);
    } catch (e) {
      setError(message(e));
    }
  }, [token]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const runningId = idea?.status === 'RUNNING' ? idea.id : null;
  useEffect(() => {
    if (runningId === null) return;
    const timer = setInterval(async () => {
      try {
        const next = await api.strategyIdea(token, runningId);
        if (next.status !== 'RUNNING') setIdea(next);
      } catch {
        // keep polling; the next try may work
      }
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [runningId, token]);

  const showForm = loaded && (writing || !idea || idea.status === 'FAILED');

  return (
    <Modal visible animationType="slide" onRequestClose={onClose} statusBarTranslucent>
      <SafeAreaProvider>
        <SafeAreaView style={styles.root}>
          <KeyboardAvoidingView
            behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
            style={styles.body}>
            <View style={styles.header}>
              <ThemedText type="smallBold" style={styles.title}>
                AI로 전략 만들기
              </ThemedText>
              <IconButton icon="close" label="닫기" onPress={onClose} size={40} />
            </View>
            <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
              {!loaded && !error && <ActivityIndicator color={Colors.dark.accent} />}
              <ErrorText message={error} />
              {!loaded && error && <Button title="다시 불러오기" tone="soft" onPress={() => void load()} />}

              {showForm && (
                <WishForm
                  key={idea?.id ?? 'new'}
                  previous={idea}
                  onStarted={(next) => {
                    setIdea(next);
                    setWriting(false);
                  }}
                />
              )}
              {!showForm && idea?.status === 'RUNNING' && (
                <Card style={styles.running}>
                  <ActivityIndicator color={Colors.dark.accent} />
                  <ThemedText type="smallBold">전략을 만들고 있어요</ThemedText>
                  <ThemedText type="small" themeColor="textSecondary" style={styles.center}>
                    과거 5년 주가로 시험까지 해요. 앱을 꺼도 되고, 끝나면 알림을 보내요.
                  </ThemedText>
                </Card>
              )}
              {!showForm && idea?.status === 'DONE' && idea.result && (
                <Results
                  idea={idea}
                  onChange={setIdea}
                  onAdopted={onAdopted}
                  onAgain={() => setWriting(true)}
                />
              )}
            </ScrollView>
          </KeyboardAvoidingView>
        </SafeAreaView>
      </SafeAreaProvider>
    </Modal>
  );
}

function WishForm({
  previous,
  onStarted,
}: {
  previous: StrategyIdea | null;
  onStarted: (idea: StrategyIdea) => void;
}) {
  const token = useToken();
  const [wish, setWish] = useState(previous?.wish ?? '');
  const [stocks, setStocks] = useState<Stock[]>(previous?.stocks ?? []);
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<StockSearchItem[] | null>(null);
  const [busy, setBusy] = useState<'search' | 'start' | null>(null);
  const [error, setError] = useState<string | null>(
    previous?.status === 'FAILED' ? previous.error : null,
  );

  const search = async () => {
    if (!query.trim()) return;
    setBusy('search');
    setError(null);
    try {
      setResults((await api.searchStocks(token, query.trim())).filter((s) => s.is_domestic));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(null);
    }
  };

  const add = (stock: Stock) => {
    if (!stocks.some((s) => s.symbol === stock.symbol)) {
      setStocks([...stocks, { symbol: stock.symbol, name: stock.name }]);
    }
    setQuery('');
    setResults(null);
  };

  const start = async () => {
    setBusy('start');
    setError(null);
    try {
      onStarted(await api.startStrategyIdea(token, wish.trim(), stocks.map((s) => s.symbol)));
    } catch (e) {
      setError(message(e));
      setBusy(null);
    }
  };

  return (
    <>
      <ThemedText type="smallBold">어떻게 사고팔고 싶으세요?</ThemedText>
      <Field
        multiline
        maxLength={500}
        style={styles.wish}
        placeholder="예: 많이 떨어졌다가 반등할 때 사고 싶어"
        value={wish}
        onChangeText={setWish}
      />
      {!wish && (
        <View style={styles.chips}>
          {EXAMPLES.map((text) => (
            <Chip key={text} label={text} selected={false} onPress={() => setWish(text)} />
          ))}
        </View>
      )}

      <ThemedText type="smallBold" style={styles.gapTop}>
        어떤 종목에 쓸까요? ({stocks.length}/{MAX_STOCKS})
      </ThemedText>
      {stocks.length > 0 && (
        <View style={styles.chips}>
          {stocks.map((s) => (
            <Chip
              key={s.symbol}
              label={`${s.name}  ✕`}
              selected
              onPress={() => setStocks(stocks.filter((other) => other.symbol !== s.symbol))}
            />
          ))}
        </View>
      )}
      {stocks.length < MAX_STOCKS && (
        <View style={styles.row}>
          <Field
            style={{ flex: 1 }}
            placeholder="국내 종목명 또는 코드"
            value={query}
            onChangeText={(text) => {
              setQuery(text);
              setResults(null);
            }}
            onSubmitEditing={search}
            returnKeyType="search"
          />
          <IconButton
            icon="search"
            label="종목 검색"
            onPress={search}
            disabled={!query.trim() || busy !== null}
            size={52}
          />
        </View>
      )}
      {results?.length === 0 && (
        <ThemedText type="small" themeColor="textSecondary">
          찾는 국내 종목이 없어요.
        </ThemedText>
      )}
      {!!results?.length && (
        <Card style={{ gap: 0, paddingVertical: Spacing.one }}>
          {results.map((s, i) => (
            <View key={`${s.market}-${s.symbol}`}>
              {i > 0 && <Divider />}
              <Pressable
                accessibilityRole="button"
                onPress={() => add(s)}
                style={({ pressed }) => [styles.result, pressed && { opacity: 0.6 }]}>
                <ThemedText style={{ flex: 1 }}>{s.name}</ThemedText>
                <ThemedText type="small" themeColor="textMuted">
                  {s.symbol}
                </ThemedText>
              </Pressable>
            </View>
          ))}
        </Card>
      )}

      <ErrorText message={error} />
      <Button
        title="전략 만들기"
        onPress={start}
        loading={busy === 'start'}
        disabled={wish.trim().length < 2 || stocks.length === 0}
      />
      <ThemedText type="small" themeColor="textSecondary">
        가격, 이동평균, RSI, 볼린저 밴드, 거래량 조건을 조합해요. 뉴스나 재무는 조건으로 쓸 수 없어요.
      </ThemedText>
    </>
  );
}

function Results({
  idea,
  onChange,
  onAdopted,
  onAgain,
}: {
  idea: StrategyIdea;
  onChange: (idea: StrategyIdea) => void;
  onAdopted: () => void;
  onAgain: () => void;
}) {
  const token = useToken();
  const [saving, setSaving] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const result = idea.result!;
  const skipped = idea.stocks.filter((s) => result.skipped.includes(s.symbol));
  const used = idea.stocks.filter((s) => !result.skipped.includes(s.symbol));

  const adopt = async (index: number) => {
    setSaving(index);
    setError(null);
    try {
      const config = await api.adoptStrategyIdea(token, idea.id, index);
      onChange({
        ...idea,
        result: {
          ...result,
          candidates: result.candidates.map((c, i) => (i === index ? { ...c, config_id: config.id } : c)),
        },
      });
      onAdopted();
    } catch (e) {
      setError(message(e));
    } finally {
      setSaving(null);
    }
  };

  return (
    <>
      <View style={{ gap: Spacing.one }}>
        <ThemedText type="smallBold">“{idea.wish}”</ThemedText>
        <ThemedText type="small" themeColor="textSecondary">
          {used.map((s) => s.name).join(', ')}
          {used.length > 1 ? '에 돈을 똑같이 나눠 시험했어요.' : '(으)로 시험했어요.'}
        </ThemedText>
        {skipped.length > 0 && (
          <ThemedText type="small" themeColor="warn">
            {skipped.map((s) => s.name).join(', ')}: 주가 기록이 짧아서 뺐어요.
          </ThemedText>
        )}
        {!!result.not_covered && (
          <ThemedText type="small" themeColor="warn">
            {result.not_covered}
          </ThemedText>
        )}
      </View>
      <ErrorText message={error} />
      {result.candidates.map((candidate, i) => (
        <CandidateCard
          key={i}
          candidate={candidate}
          result={result}
          saving={saving === i}
          disabled={saving !== null}
          onAdopt={() => void adopt(i)}
        />
      ))}
      <Button title="다르게 만들어 보기" tone="soft" onPress={onAgain} />
      <ThemedText type="small" themeColor="textSecondary">
        수수료와 세금은 넣고 손절은 뺀 결과예요. 과거에 잘 맞았다고 앞으로도 맞는 것은 아니에요. 등록한 전략의
        신호는 허브가 참고하고, 주문할지는 허브가 정해요.
      </ThemedText>
    </>
  );
}

function CandidateCard({
  candidate,
  result,
  saving,
  disabled,
  onAdopt,
}: {
  candidate: StrategyCandidate;
  result: NonNullable<StrategyIdea['result']>;
  saving: boolean;
  disabled: boolean;
  onAdopt: () => void;
}) {
  return (
    <Card style={{ gap: Spacing.three }}>
      <View style={{ gap: Spacing.one }}>
        <ThemedText type="smallBold" style={{ fontSize: 18 }}>
          {candidate.name}
        </ThemedText>
        {!!candidate.idea && (
          <ThemedText type="small" themeColor="textSecondary">
            {candidate.idea}
          </ThemedText>
        )}
      </View>
      <Conditions title={candidate.buy.length > 1 ? '모두 맞으면 사요' : '이럴 때 사요'} texts={candidate.buy} />
      <Conditions title={candidate.sell.length > 1 ? '하나라도 맞으면 팔아요' : '이럴 때 팔아요'} texts={candidate.sell} />
      <Divider />
      <ThemedText type="smallBold" style={{ color: TONE_COLOR[candidate.verdict.tone] }}>
        {candidate.verdict.text}
      </ThemedText>
      <View style={styles.row}>
        <Numbers title="AI가 못 본 기간" period={result.unseen_period} test={candidate.unseen} />
        <Numbers title="AI가 본 기간" period={result.seen_period} test={candidate.seen} />
      </View>
      {candidate.config_id ? (
        <ThemedText type="smallBold" themeColor="ok" style={styles.center}>
          전략 목록에 등록했어요
        </ThemedText>
      ) : (
        <Button title="이 전략 쓰기" onPress={onAdopt} loading={saving} disabled={disabled} />
      )}
    </Card>
  );
}

function Conditions({ title, texts }: { title: string; texts: string[] }) {
  return (
    <View style={{ gap: Spacing.half }}>
      <ThemedText type="small" themeColor="textMuted">
        {title}
      </ThemedText>
      {texts.map((text) => (
        <ThemedText key={text}>{text}</ThemedText>
      ))}
    </View>
  );
}

function Numbers({
  title,
  period,
  test,
}: {
  title: string;
  period: { start: string; end: string };
  test: TestResult;
}) {
  const rows = [
    ['그냥 보유', percent(test.buy_and_hold)],
    ['가장 크게 떨어진 폭', percent(test.max_drawdown)],
    ['사고판 횟수', `${test.trades}번`],
    ['번 횟수', `${test.wins}번`],
  ];
  return (
    <View style={styles.numbers}>
      <ThemedText type="smallBold">{title}</ThemedText>
      <ThemedText type="small" themeColor="textMuted">
        {month(period.start)}~{month(period.end)}
      </ThemedText>
      <ThemedText
        type="smallBold"
        themeColor={test.return_rate >= 0 ? 'buy' : 'sell'}
        style={{ fontSize: 22, lineHeight: 30 }}>
        {percent(test.return_rate)}
      </ThemedText>
      {rows.map(([label, value]) => (
        <View key={label}>
          <ThemedText type="small" themeColor="textMuted">
            {label}
          </ThemedText>
          <ThemedText type="small">{value}</ThemedText>
        </View>
      ))}
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, alignItems: 'center', backgroundColor: Colors.dark.background },
  body: { flex: 1, width: '100%', maxWidth: MaxContentWidth },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: Spacing.three,
    paddingVertical: Spacing.two,
  },
  title: { flex: 1, fontSize: 20, lineHeight: 28 },
  content: { padding: Spacing.three, gap: Spacing.three, paddingBottom: Spacing.six },
  row: { flexDirection: 'row', alignItems: 'stretch', gap: Spacing.two },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: Spacing.two },
  wish: { minHeight: 96, textAlignVertical: 'top' },
  gapTop: { marginTop: Spacing.two },
  result: { flexDirection: 'row', alignItems: 'center', gap: Spacing.two, paddingVertical: 12 },
  running: { alignItems: 'center', paddingVertical: Spacing.five },
  center: { textAlign: 'center' },
  numbers: {
    flex: 1,
    gap: Spacing.one,
    padding: 12,
    borderRadius: 14,
    backgroundColor: Colors.dark.backgroundRecessed,
  },
});
