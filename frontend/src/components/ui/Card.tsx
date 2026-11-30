import React from 'react';
import { clsx } from 'clsx';

interface CardProps extends React.HTMLAttributes<HTMLDivElement> {
  padding?: boolean;
}

export function Card({ className, padding = true, ...props }: CardProps) {
  return (
    <div
      className={clsx(
        'bg-surface border border-border rounded',
        padding && 'p-4',
        className
      )}
      {...props}
    />
  );
}
