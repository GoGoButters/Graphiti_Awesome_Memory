import React from 'react';
import { clsx } from 'clsx';

interface InputProps extends React.InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  error?: string;
  help?: string;
}

export const Input = React.forwardRef<HTMLInputElement, InputProps>(
  ({ label, error, help, className, ...props }, ref) => {
    return (
      <div className="space-y-1">
        {label && (
          <label className="block text-sm font-medium text-foreground-secondary">
            {label}
          </label>
        )}
        <input
          ref={ref}
          className={clsx(
            'w-full px-3 py-1.5 text-sm rounded border bg-background text-foreground',
            'border-border focus:border-primary focus:outline-none',
            'placeholder:text-muted-foreground',
            error && 'border-error',
            className
          )}
          {...props}
        />
        {help && !error && <p className="text-xs text-muted-foreground">{help}</p>}
        {error && <p className="text-xs text-error">{error}</p>}
      </div>
    );
  }
);

Input.displayName = 'Input';

interface TextareaProps extends React.TextareaHTMLAttributes<HTMLTextAreaElement> {
  label?: string;
  error?: string;
  help?: string;
}

export const Textarea = React.forwardRef<HTMLTextAreaElement, TextareaProps>(
  ({ label, error, help, className, ...props }, ref) => {
    return (
      <div className="space-y-1">
        {label && (
          <label className="block text-sm font-medium text-foreground-secondary">
            {label}
          </label>
        )}
        <textarea
          ref={ref}
          className={clsx(
            'w-full px-3 py-1.5 text-sm rounded border bg-background text-foreground',
            'border-border focus:border-primary focus:outline-none resize-y min-h-[80px]',
            'placeholder:text-muted-foreground',
            error && 'border-error',
            className
          )}
          {...props}
        />
        {help && !error && <p className="text-xs text-muted-foreground">{help}</p>}
        {error && <p className="text-xs text-error">{error}</p>}
      </div>
    );
  }
);

Textarea.displayName = 'Textarea';
