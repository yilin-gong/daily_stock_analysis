import { render, screen, within, fireEvent } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { Pagination } from '../Pagination';

describe('Pagination accessibility', () => {
  it('labels navigation and its controls and exposes the current page', () => {
    const changePage = vi.fn();
    render(<Pagination currentPage={5} totalPages={20} onPageChange={changePage} />);

    const navigation = screen.getByRole('navigation', { name: '分页' });
    expect(within(navigation).getByRole('button', { name: '5', current: 'page' })).toBeInTheDocument();
    fireEvent.click(within(navigation).getByRole('button', { name: '上一页' }));
    fireEvent.click(within(navigation).getByRole('button', { name: '下一页' }));
    expect(changePage.mock.calls).toEqual([[4], [6]]);
  });
});
