import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { StockBarItemComponent } from '../StockBarItem';
import { StockBar } from '../StockBar';
import type { StockBarItem } from '../../../types/analysis';

const issue1600Item: StockBarItem = {
  id: 1,
  stockCode: '600519',
  stockName: '贵州茅台股票股份有限公司',
  sentimentScore: 62,
  operationAdvice: '观望',
  analysisCount: 2,
  lastAnalysisTime: '2026-05-31T04:52:00Z',
  marketPhaseSummary: {
    market: 'CN',
    phase: 'non_trading',
    warnings: [],
  },
};

describe('StockBarItemComponent', () => {
  it('keeps opening and deleting a history record independently focusable', () => {
    const onClick = vi.fn();
    const onDelete = vi.fn();
    const { rerender } = render(
      <StockBarItemComponent item={issue1600Item} isViewing onClick={onClick} onDelete={onDelete} />,
    );
    const open = screen.getByRole('button', { name: /^贵州茅台股票股份有限公司 600519 历史记录$/ });
    const remove = screen.getByRole('button', { name: /删除 贵州茅台股票股份有限公司 历史记录/ });
    expect(open).toHaveAttribute('aria-current', 'true');
    expect(open.contains(remove)).toBe(false);
    expect(remove.parentElement?.closest('button')).toBeNull();

    open.focus();
    expect(open).toHaveFocus();
    remove.focus();
    expect(remove).toHaveFocus();
    fireEvent.click(remove);
    expect(onDelete).toHaveBeenCalledWith('600519');
    expect(onClick).not.toHaveBeenCalled();

    rerender(<StockBarItemComponent item={issue1600Item} isViewing onClick={onClick} onDelete={onDelete} isDeleting />);
    expect(remove).toBeDisabled();
    expect(open).toBeEnabled();
    fireEvent.click(open);
    expect(onClick).toHaveBeenCalledWith(1);
  });

  it('keeps market phase in the meta row instead of the action row', () => {
    render(
      <StockBarItemComponent
        item={issue1600Item}
        isViewing={false}
        onClick={vi.fn()}
        onDelete={vi.fn()}
      />,
    );

    const actions = screen.getByTestId('history-card-actions');
    const meta = screen.getByTestId('history-card-meta');

    expect(within(actions).getByText('观望 62')).toBeInTheDocument();
    expect(within(actions).getByRole('button', { name: /删除 贵州茅台股票股份有限公司 历史记录/ })).toBeInTheDocument();
    expect(within(actions).queryByText('CN · 非交易日')).not.toBeInTheDocument();
    expect(within(meta).getByText('CN · 非交易日')).toBeVisible();

    expect(screen.getByText('贵州茅台股票股份.')).toBeVisible();
    expect(
      screen.getByRole('button', {
        name: /^贵州茅台股票股份有限公司 600519 历史记录$/,
      }),
    ).toBeInTheDocument();
  });

  it('uses structured action before legacy operation advice', () => {
    render(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: 'avoid',
          actionLabel: '回避',
          operationAdvice: '买入',
          sentimentScore: 35,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    const actions = screen.getByTestId('history-card-actions');
    expect(within(actions).getByText('回避 35')).toBeInTheDocument();
    expect(within(actions).queryByText('买入 35')).not.toBeInTheDocument();
  });

  it('uses the unified legacy fallback for negated buy advice without structured action', () => {
    render(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: null,
          actionLabel: null,
          operationAdvice: '不建议买入，等待确认',
          sentimentScore: 28,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    const actions = screen.getByTestId('history-card-actions');
    expect(within(actions).getByText('回避 28')).toBeInTheDocument();
    expect(within(actions).queryByText('买入 28')).not.toBeInTheDocument();
  });

  it('uses the unified legacy fallback for backend-aligned hold advice without structured action', () => {
    render(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: null,
          actionLabel: null,
          operationAdvice: '洗盘观察',
          sentimentScore: 48,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    const actions = screen.getByTestId('history-card-actions');
    expect(within(actions).getByText('持有 48')).toBeInTheDocument();
  });

  it('does not render ambiguous English legacy advice as a buy action', () => {
    render(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: null,
          actionLabel: null,
          operationAdvice: 'buy or sell',
          sentimentScore: 28,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    const actions = screen.getByTestId('history-card-actions');
    expect(within(actions).queryByText('buy 28')).not.toBeInTheDocument();
    expect(within(actions).getByText(/28/)).toBeInTheDocument();
  });

  it('does not render financial compound English advice as an action badge', () => {
    const { rerender } = render(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: null,
          actionLabel: null,
          operationAdvice: 'no selloff risk',
          sentimentScore: 28,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    let actions = screen.getByTestId('history-card-actions');
    expect(within(actions).queryByText('持有 28')).not.toBeInTheDocument();
    expect(within(actions).getByText(/28/)).toBeInTheDocument();

    rerender(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: null,
          actionLabel: null,
          operationAdvice: 'sell-off risk remains low',
          sentimentScore: 31,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    actions = screen.getByTestId('history-card-actions');
    expect(within(actions).queryByText('卖出 31')).not.toBeInTheDocument();
    expect(within(actions).getByText(/31/)).toBeInTheDocument();
  });

  it('does not render Chinese financial context legacy advice as an action badge', () => {
    const { rerender } = render(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: null,
          actionLabel: null,
          operationAdvice: '买盘增强，继续观察',
          sentimentScore: 32,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    let actions = screen.getByTestId('history-card-actions');
    expect(within(actions).queryByText('买入 32')).not.toBeInTheDocument();
    expect(within(actions).getByText(/32/)).toBeInTheDocument();

    rerender(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: null,
          actionLabel: null,
          operationAdvice: '卖压缓解，继续观察',
          sentimentScore: 34,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    actions = screen.getByTestId('history-card-actions');
    expect(within(actions).queryByText('卖出 34')).not.toBeInTheDocument();
    expect(within(actions).getByText(/34/)).toBeInTheDocument();
  });

  it('does not render multi-guard legacy advice as an action badge', () => {
    render(
      <StockBarItemComponent
        item={{
          ...issue1600Item,
          action: null,
          actionLabel: null,
          operationAdvice: 'risk alert, avoid buying',
          sentimentScore: 28,
        }}
        isViewing={false}
        onClick={vi.fn()}
      />,
    );

    const actions = screen.getByTestId('history-card-actions');
    expect(within(actions).queryByText('回避 28')).not.toBeInTheDocument();
    expect(within(actions).queryByText('预警 28')).not.toBeInTheDocument();
    expect(within(actions).getByText(/28/)).toBeInTheDocument();
  });
});


describe('StockBar selection', () => {
  it('labels each row and sends batch deletion only for selections still visible', async () => {
    const another = { ...issue1600Item, id: 2, stockCode: 'MSFT', stockName: 'Microsoft' };
    const onDeleteStock = vi.fn();
    const onItemClick = vi.fn();
    const { rerender } = render(
      <StockBar items={[issue1600Item, another]} isLoading={false} onDeleteStock={onDeleteStock} onItemClick={onItemClick} />,
    );
    const first = screen.getByRole('checkbox', { name: /选择 贵州茅台.*600519 的历史记录/ });
    const second = screen.getByRole('checkbox', { name: '选择 Microsoft MSFT 的历史记录' });
    fireEvent.click(first);
    fireEvent.click(second);
    expect(second).toBeChecked();

    fireEvent.click(screen.getByRole('button', { name: '删除' }));
    rerender(<StockBar items={[another]} isLoading={false} onDeleteStock={onDeleteStock} onItemClick={onItemClick} />);
    const dialog = screen.getByRole('alertdialog', { name: '删除标的历史报告' });
    expect(dialog).toHaveTextContent('1 个标的（MSFT）');
    expect(dialog).toHaveTextContent('当前记录数为 2 份');
    expect(onDeleteStock).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: '删除' }));
    await waitFor(() => expect(onDeleteStock).toHaveBeenCalledTimes(1));
    expect(onDeleteStock).toHaveBeenCalledWith('MSFT');
    expect(onItemClick).not.toHaveBeenCalled();
  });

  it('focuses Cancel in the single-symbol confirmation and returns to the trigger without deleting', () => {
    const onDeleteStock = vi.fn();
    render(<StockBar items={[issue1600Item]} isLoading={false} onDeleteStock={onDeleteStock} onItemClick={vi.fn()} />);
    const remove = screen.getByRole('button', { name: /删除 贵州茅台/ });
    remove.focus();
    fireEvent.click(remove);
    const dialog = screen.getByRole('alertdialog', { name: '删除标的历史报告' });
    expect(dialog).toHaveTextContent('全部已保存报告');
    expect(within(dialog).getByRole('button', { name: '取消' })).toHaveFocus();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(remove).toHaveFocus();
    expect(onDeleteStock).not.toHaveBeenCalled();
  });

  it('reports the completed and failed symbols and stops the batch after an error', async () => {
    const second = { ...issue1600Item, id: 2, stockCode: 'MSFT', stockName: 'Microsoft' };
    const third = { ...issue1600Item, id: 3, stockCode: 'NVDA', stockName: 'NVIDIA' };
    const onDeleteStock = vi.fn().mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error('fixture failure'));
    render(<StockBar items={[issue1600Item, second, third]} isLoading={false} onDeleteStock={onDeleteStock} onItemClick={vi.fn()} />);
    fireEvent.click(screen.getByRole('checkbox', { name: '全选当前个股' }));
    fireEvent.click(screen.getByRole('button', { name: '删除' }));
    const dialog = screen.getByRole('alertdialog', { name: '删除标的历史报告' });
    expect(dialog).toHaveTextContent('3 个标的（600519, MSFT, NVDA）');
    fireEvent.click(within(dialog).getByRole('button', { name: '删除' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('已完成 1 个标的的删除，未能完成 MSFT');
    expect(onDeleteStock.mock.calls).toEqual([['600519'], ['MSFT']]);
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: '选择 NVIDIA NVDA 的历史记录' })).toBeChecked();
  });
});
