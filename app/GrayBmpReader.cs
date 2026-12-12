// SPDX-License-Identifier: AGPL-3.0-only
using System;
using System.IO;

namespace ReportFlow.Ocr
{
    public sealed class GrayBmpImage
    {
        public GrayBmpImage(int width, int height, float dpi, byte[] pixels)
        {
            Width = width;
            Height = height;
            Dpi = dpi;
            Pixels = pixels;
        }

        public int Width { get; private set; }
        public int Height { get; private set; }
        public float Dpi { get; private set; }
        public byte[] Pixels { get; private set; }
    }

    public static class GrayBmpReader
    {
        private const int HeaderSize = 14 + 40;
        private const int PaletteSize = 256;
        private const int PixelOffset = HeaderSize + PaletteSize * 4;
        private const int MaxSide = 6000;
        private const int MaxPixels = 18000000;
        private const int MaxPixelsPerMeter = 11811;

        // The application creates uncompressed 8-bit BMPs with a 256-entry identity gray palette.
        public static GrayBmpImage TryRead(string path, int rotation, int engineMaxSide)
        {
            if (rotation != 0 && rotation != 90 && rotation != 180 && rotation != 270)
                return null;
            int limit = Math.Min(MaxSide, engineMaxSide);
            try
            {
                using (FileStream stream = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.Read))
                using (BinaryReader reader = new BinaryReader(stream))
                {
                    if (stream.Length < PixelOffset || stream.Length > PixelOffset + MaxPixels + MaxSide * 3)
                        return null;
                    if (reader.ReadUInt16() != 0x4d42 || reader.ReadUInt32() != stream.Length ||
                        reader.ReadUInt32() != 0 || reader.ReadUInt32() != PixelOffset ||
                        reader.ReadUInt32() != 40)
                        return null;

                    int width = reader.ReadInt32();
                    int signedHeight = reader.ReadInt32();
                    if (width <= 0 || width > limit || signedHeight == 0 ||
                        signedHeight < -limit || signedHeight > limit)
                        return null;
                    int height = Math.Abs(signedHeight);
                    if ((long)width * height > MaxPixels || reader.ReadUInt16() != 1 ||
                        reader.ReadUInt16() != 8 || reader.ReadUInt32() != 0)
                        return null;

                    int stride = (width + 3) & ~3;
                    int dataLength = stride * height;
                    uint imageSize = reader.ReadUInt32();
                    int horizontalDensity = reader.ReadInt32();
                    int verticalDensity = reader.ReadInt32();
                    uint colorsUsed = reader.ReadUInt32();
                    uint colorsImportant = reader.ReadUInt32();
                    if (stream.Length != PixelOffset + dataLength || (imageSize != 0 && imageSize != dataLength) ||
                        horizontalDensity < 1 || horizontalDensity > MaxPixelsPerMeter ||
                        horizontalDensity != verticalDensity ||
                        (colorsUsed != 0 && colorsUsed != PaletteSize) ||
                        (colorsImportant != 0 && colorsImportant != PaletteSize))
                        return null;

                    for (uint entry = 0; entry < PaletteSize; ++entry)
                        if ((reader.ReadUInt32() & 0xffffff) != entry * 0x010101)
                            return null;

                    byte[] pixels = new byte[width * height];
                    byte[] row = new byte[stride];
                    for (int index = 0; index < height; ++index)
                    {
                        if (!ReadRow(stream, row))
                            return null;
                        int target = signedHeight > 0 ? height - 1 - index : index;
                        Buffer.BlockCopy(row, 0, pixels, target * width, width);
                    }

                    float dpi = (float)(horizontalDensity * 0.0254);
                    if (rotation == 180)
                        Array.Reverse(pixels);
                    if (rotation == 90 || rotation == 270)
                        return new GrayBmpImage(height, width, dpi, RotateQuarterTurn(pixels, width, height, rotation == 90));
                    return new GrayBmpImage(width, height, dpi, pixels);
                }
            }
            catch (IOException)
            {
                return null;
            }
            catch (UnauthorizedAccessException)
            {
                return null;
            }
            catch (ArgumentException)
            {
                return null;
            }
            catch (NotSupportedException)
            {
                return null;
            }
        }

        private static bool ReadRow(Stream stream, byte[] row)
        {
            int position = 0;
            while (position < row.Length)
            {
                int count = stream.Read(row, position, row.Length - position);
                if (count == 0)
                    return false;
                position += count;
            }
            return true;
        }

        private static byte[] RotateQuarterTurn(byte[] source, int width, int height, bool clockwise)
        {
            byte[] target = new byte[source.Length];
            const int tile = 32;
            int destinationStep = clockwise ? -1 : 1;
            for (int top = 0; top < height; top += tile)
            {
                int bottom = Math.Min(top + tile, height);
                for (int left = 0; left < width; left += tile)
                {
                    int right = Math.Min(left + tile, width);
                    for (int x = left; x < right; ++x)
                    {
                        int destination = clockwise ? x * height + height - 1 - top : (width - 1 - x) * height + top;
                        int index = top * width + x;
                        for (int y = top; y < bottom; ++y)
                        {
                            target[destination] = source[index];
                            destination += destinationStep;
                            index += width;
                        }
                    }
                }
            }
            return target;
        }
    }
}
