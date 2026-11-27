import React, { useId } from "react";

export interface BrandLogoProps {
  theme?: "light" | "dark";
  size?: number;
  showWordmark?: boolean;
  className?: string;
}

/**
 * PaperFlow geometric brand mark & optical wordmark.
 * Pure vector craft: continuous-curve macOS squircle, architectural layered folded sheets,
 * single Apple Blue fold accent, top-edge specular hairline. No gradients, no glow, no subtitle.
 */
export const BrandLogo: React.FC<BrandLogoProps> = ({
  theme = "light",
  size = 30,
  showWordmark = true,
  className = "",
}) => {
  const uid = useId().replace(/:/g, "");
  const isDark = theme === "dark";

  // Hardware-grade monochrome tile palette (zero purple/multicolor gradients, zero glow)
  const tileFill = isDark ? "#242428" : "#18181B";
  const tileRing = isDark ? "rgba(255, 255, 255, 0.14)" : "rgba(0, 0, 0, 0.12)";
  const topSpecular = isDark ? "rgba(255, 255, 255, 0.34)" : "rgba(255, 255, 255, 0.26)";
  const rearSheetFill = "#FFFFFF";
  const rearSheetOpacity = isDark ? 0.2 : 0.22;
  const frontSheetFill = isDark ? "#F5F5F7" : "#FFFFFF";
  const accentBlue = isDark ? "#0A84FF" : "#0071E3";
  const inkStroke = "#18181B";

  const wordmarkSize = Math.max(13, Math.round(size * 0.54));
  const paperColor = isDark ? "#F5F5F7" : "#1D1D1F";
  const flowColor = isDark ? "#A1A1A6" : "#515154";

  return (
    <div
      className={`pf-brand-logo ${className}`.trim()}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: Math.max(6, Math.round(size * 0.28)),
        userSelect: "none",
        lineHeight: 1,
        whiteSpace: "nowrap",
      }}
    >
      <svg
        width={size}
        height={size}
        viewBox="0 0 64 64"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        role="img"
        aria-label="PaperFlow"
        style={{
          display: "block",
          flexShrink: 0,
        }}
      >
        <defs>
          <clipPath id={`pf-squircle-${uid}`}>
            <path d="M 21 1 H 43 C 57.4 1 63 6.6 63 21 V 43 C 63 57.4 57.4 63 43 63 H 21 C 6.6 63 1 57.4 1 43 V 21 C 1 6.6 6.6 1 21 1 Z" />
          </clipPath>
        </defs>

        {/* Continuous-curve macOS squircle body */}
        <g clipPath={`url(#pf-squircle-${uid})`}>
          <path
            d="M 21 1 H 43 C 57.4 1 63 6.6 63 21 V 43 C 63 57.4 57.4 63 43 63 H 21 C 6.6 63 1 57.4 1 43 V 21 C 1 6.6 6.6 1 21 1 Z"
            fill={tileFill}
          />

          {/* Rear architectural paper sheet */}
          <rect
            x="23"
            y="14.5"
            width="25"
            height="27"
            rx="4"
            fill={rearSheetFill}
            fillOpacity={rearSheetOpacity}
          />

          {/* Front folded paper sheet */}
          <path
            d="M 20 20.5 H 32 L 41.5 30 V 45.5 C 41.5 47.7 39.7 49.5 37.5 49.5 H 20 C 17.8 49.5 16 47.7 16 45.5 V 24.5 C 16 22.3 17.8 20.5 20 20.5 Z"
            fill={frontSheetFill}
          />

          {/* Subtle tactile crease shadow beneath folded corner */}
          <path
            d="M 32.3 30 H 41.5 V 32.4 L 33.1 30.9 Z"
            fill="#000000"
            fillOpacity="0.14"
          />

          {/* Single refined Apple Blue folded corner accent */}
          <path
            d="M 32 20.5 L 41.5 30 H 34.8 C 33.25 30 32 28.75 32 27.2 Z"
            fill={accentBlue}
          />

          {/* Flowing ribbon stroke & precision anchor rule on front sheet */}
          <path
            d="M 21.2 36.2 C 24.3 32.8 27.7 32.8 30.5 35.8 C 32.3 37.7 34.4 37.7 36.4 35.6"
            stroke={inkStroke}
            strokeWidth="2.8"
            strokeLinecap="round"
          />
          <path
            d="M 21.2 42.8 H 32.8"
            stroke={inkStroke}
            strokeOpacity="0.32"
            strokeWidth="2.4"
            strokeLinecap="round"
          />
        </g>

        {/* Precision rim ring & subtle top-edge specular hairline */}
        <path
          d="M 21 1.5 H 43 C 57 1.5 62.5 7 62.5 21 V 43 C 62.5 57 57 62.5 43 62.5 H 21 C 7 62.5 1.5 57 1.5 43 V 21 C 1.5 7 7 1.5 21 1.5 Z"
          stroke={tileRing}
          strokeWidth="1"
        />
        <path
          d="M 13.5 2.4 C 16 1.85 18.5 1.7 21 1.7 H 43 C 45.5 1.7 48 1.85 50.5 2.4"
          stroke={topSpecular}
          strokeWidth="1.15"
          strokeLinecap="round"
        />
      </svg>

      {showWordmark && (
        <span
          style={{
            display: "inline-flex",
            alignItems: "baseline",
            flexShrink: 0,
            whiteSpace: "nowrap",
            fontFamily:
              '-apple-system, BlinkMacSystemFont, "SF Pro Display", "SF Pro Text", system-ui, sans-serif',
            fontSize: `${wordmarkSize}px`,
            lineHeight: 1,
            letterSpacing: "-0.025em",
            fontOpticalSizing: "auto",
          }}
        >
          <span style={{ fontWeight: 650, color: paperColor }}>Paper</span>
          <span style={{ fontWeight: 450, color: flowColor }}>Flow</span>
        </span>
      )}
    </div>
  );
};

export default BrandLogo;
