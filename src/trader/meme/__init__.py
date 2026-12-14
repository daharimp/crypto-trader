"""Meme coin research on Solana (ADR-066): a read-only data recorder, paper only.

Nothing in this package holds a wallet, signs, sends a transaction or places an order. It reads
public, keyless market data (GeckoTerminal, DexScreener, RugCheck) and appends it to files
under ``data/meme/`` so wallet scores, scam lists and a later paper bot can be built and
replayed on real history.
"""
