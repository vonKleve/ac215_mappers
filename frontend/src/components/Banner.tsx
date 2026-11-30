import styles from "./Banner.module.css";

interface BannerProps {
  variant: "error" | "warning" | "success";
  message: string;
  onDismiss?: () => void;
}

export function Banner({ variant, message, onDismiss }: BannerProps) {
  return (
    <div className={`${styles.banner} ${styles[variant]}`}>
      <span className={styles.message}>{message}</span>
      {onDismiss && (
        <button className={styles.dismiss} onClick={onDismiss} aria-label="Dismiss">
          ×
        </button>
      )}
    </div>
  );
}
