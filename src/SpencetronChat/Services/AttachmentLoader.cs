using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;
using System.Xml.Linq;
using UglyToad.PdfPig;
using UglyToad.PdfPig.Content;
using UglyToad.PdfPig.DocumentLayoutAnalysis.TextExtractor;

namespace SpencetronChat.Services;

/// <summary>
/// Validates and prepares files the user attaches to a chat message.
/// Limits: at most <see cref="MaxFilesPerMessage"/> files per message, each at most
/// <see cref="MaxFileBytes"/> (15 MB). Images are checked by their magic bytes; documents are
/// converted to plain text locally so any OpenAI-compatible model can read them.
/// </summary>
public static class AttachmentLoader
{
    /// <summary>Per-file size limit: 15 MB.</summary>
    public const long MaxFileBytes = 15L * 1024 * 1024;

    /// <summary>Files allowed in one message: 15.</summary>
    public const int MaxFilesPerMessage = 15;

    /// <summary>Extracted characters kept per document before truncating.</summary>
    public const int MaxDocumentChars = 120_000;

    /// <summary>Extracted characters kept across all documents of one message.</summary>
    public const int MaxTotalDocumentChars = 300_000;

    public static readonly string[] ImageExtensions =
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    };

    public static readonly string[] DocumentExtensions =
    {
        ".pdf", ".docx", ".doc", ".odt", ".rtf",
        ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".log",
        ".yaml", ".yml", ".ini", ".cfg", ".cs", ".js", ".ts", ".py", ".java", ".c", ".cpp",
        ".h", ".hpp", ".sql", ".ps1", ".sh",
    };

    /// <summary>Filter string for the Open File dialog (images + documents + all files).</summary>
    public static string FileDialogFilter
    {
        get
        {
            string images = string.Join(";", ImageExtensions.Select(e => "*" + e));
            string docs = string.Join(";", DocumentExtensions.Select(e => "*" + e));
            return $"Images and documents|{images};{docs}|Images|{images}|Documents|{docs}|All files|*.*";
        }
    }

    private static readonly Dictionary<string, string> ImageMimeByExtension = new(StringComparer.OrdinalIgnoreCase)
    {
        [".png"] = "image/png",
        [".jpg"] = "image/jpeg",
        [".jpeg"] = "image/jpeg",
        [".gif"] = "image/gif",
        [".webp"] = "image/webp",
        [".bmp"] = "image/bmp",
    };

    private static readonly Dictionary<string, string> DocumentMimeByExtension = new(StringComparer.OrdinalIgnoreCase)
    {
        [".pdf"] = "application/pdf",
        [".docx"] = "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        [".doc"] = "application/msword",
        [".odt"] = "application/vnd.oasis.opendocument.text",
        [".rtf"] = "application/rtf",
        [".txt"] = "text/plain",
        [".md"] = "text/markdown",
        [".markdown"] = "text/markdown",
        [".csv"] = "text/csv",
        [".tsv"] = "text/tab-separated-values",
        [".json"] = "application/json",
        [".xml"] = "application/xml",
        [".html"] = "text/html",
        [".htm"] = "text/html",
        [".log"] = "text/plain",
        [".yaml"] = "text/yaml",
        [".yml"] = "text/yaml",
        [".ini"] = "text/plain",
        [".cfg"] = "text/plain",
        [".cs"] = "text/plain",
        [".js"] = "text/plain",
        [".ts"] = "text/plain",
        [".py"] = "text/plain",
        [".java"] = "text/plain",
        [".c"] = "text/plain",
        [".cpp"] = "text/plain",
        [".h"] = "text/plain",
        [".hpp"] = "text/plain",
        [".sql"] = "text/plain",
        [".ps1"] = "text/plain",
        [".sh"] = "text/plain",
    };

    /// <summary>True when the extension is one of the image types this app can validate.</summary>
    public static bool IsImageExtension(string extension) =>
        ImageMimeByExtension.ContainsKey(NormalizeExtension(extension));

    /// <summary>True when the extension is one of the document types this app can extract text from.</summary>
    public static bool IsDocumentExtension(string extension) =>
        DocumentMimeByExtension.ContainsKey(NormalizeExtension(extension));

    /// <summary>True when the extension is supported at all (image or document).</summary>
    public static bool IsSupportedExtension(string extension) =>
        IsImageExtension(extension) || IsDocumentExtension(extension);

    /// <summary>
    /// Reads and validates one file. Throws <see cref="AttachmentException"/> with a readable
    /// message when the file is missing, empty, too large, unsupported or unreadable.
    /// </summary>
    public static ChatAttachment Load(string path)
    {
        if (string.IsNullOrWhiteSpace(path))
        {
            throw new AttachmentException("No file path was given.");
        }

        string name = Path.GetFileName(path);
        if (Directory.Exists(path))
        {
            throw new AttachmentException($"\"{name}\" is a folder. Attach individual files instead.");
        }

        if (!File.Exists(path))
        {
            throw new AttachmentException($"\"{name}\" was not found.");
        }

        var info = new FileInfo(path);
        if (info.Length == 0)
        {
            throw new AttachmentException($"\"{name}\" is empty.");
        }

        if (info.Length > MaxFileBytes)
        {
            throw new AttachmentException(
                $"\"{name}\" is {ChatAttachment.FormatSize(info.Length)}. The limit is 15 MB per file.");
        }

        string extension = NormalizeExtension(Path.GetExtension(path));
        if (!IsSupportedExtension(extension))
        {
            throw new AttachmentException(
                $"\"{name}\" is not a supported file type. Attach images (PNG, JPG, GIF, WebP, BMP) or documents (PDF, DOCX, DOC, ODT, RTF, TXT, MD, CSV, JSON, XML, HTML and code/text files).");
        }

        byte[] bytes;
        try
        {
            bytes = File.ReadAllBytes(path);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or NotSupportedException)
        {
            throw new AttachmentException($"Could not read \"{name}\": {ex.Message}");
        }

        if (IsImageExtension(extension))
        {
            string? detected = DetectImageMime(bytes);
            if (detected is null || !string.Equals(detected, ImageMimeByExtension[extension], StringComparison.OrdinalIgnoreCase))
            {
                throw new AttachmentException(
                    $"\"{name}\" is not a valid {extension.TrimStart('.').ToUpperInvariant()} image (its content does not match the extension, or it is damaged).");
            }

            return new ChatAttachment
            {
                FileName = name,
                Kind = AttachmentKind.Image,
                MediaType = detected,
                SizeBytes = bytes.LongLength,
                ImageBytes = bytes,
            };
        }

        string text = ExtractDocumentText(bytes, extension, name);
        text = text.Replace("\r\n", "\n").Replace('\r', '\n').Trim();
        if (text.Length == 0)
        {
            throw new AttachmentException($"No readable text could be extracted from \"{name}\".");
        }

        bool truncated = false;
        if (text.Length > MaxDocumentChars)
        {
            text = text[..MaxDocumentChars] + "\n[... document truncated to fit the context ...]";
            truncated = true;
        }

        return new ChatAttachment
        {
            FileName = name,
            Kind = AttachmentKind.Document,
            MediaType = DocumentMimeByExtension[extension],
            SizeBytes = bytes.LongLength,
            DocumentText = text,
            WasTruncated = truncated,
        };
    }

    /// <summary>
    /// Fits a set of loaded attachments into the total document text budget, dropping/truncating
    /// later long documents if needed. Never mutates the inputs.
    /// </summary>
    public static IReadOnlyList<ChatAttachment> ApplyTotalBudget(IReadOnlyList<ChatAttachment> attachments)
    {
        ArgumentNullException.ThrowIfNull(attachments);
        int remaining = MaxTotalDocumentChars;
        var result = new List<ChatAttachment>(attachments.Count);
        foreach (ChatAttachment attachment in attachments)
        {
            if (attachment.Kind != AttachmentKind.Document || attachment.DocumentText is null)
            {
                result.Add(attachment);
                continue;
            }

            string text = attachment.DocumentText;
            if (remaining <= 0)
            {
                text = "[... document text omitted: total document limit reached for this message ...]";
            }
            else if (text.Length > remaining)
            {
                text = text[..remaining] + "\n[... document truncated: total document limit reached for this message ...]";
            }

            remaining -= Math.Min(text.Length, remaining);
            if (ReferenceEquals(text, attachment.DocumentText))
            {
                result.Add(attachment);
            }
            else
            {
                result.Add(new ChatAttachment
                {
                    FileName = attachment.FileName,
                    Kind = attachment.Kind,
                    MediaType = attachment.MediaType,
                    SizeBytes = attachment.SizeBytes,
                    DocumentText = text,
                    WasTruncated = true,
                });
            }
        }

        return result;
    }

    /// <summary>Identifies PNG, JPEG, GIF, WebP or BMP from the first bytes, else null.</summary>
    public static string? DetectImageMime(ReadOnlySpan<byte> bytes)
    {
        if (bytes.Length >= 8
            && bytes[0] == 0x89 && bytes[1] == 0x50 && bytes[2] == 0x4E && bytes[3] == 0x47
            && bytes[4] == 0x0D && bytes[5] == 0x0A && bytes[6] == 0x1A && bytes[7] == 0x0A)
        {
            return "image/png";
        }

        if (bytes.Length >= 3 && bytes[0] == 0xFF && bytes[1] == 0xD8 && bytes[2] == 0xFF)
        {
            return "image/jpeg";
        }

        if (bytes.Length >= 6
            && bytes[0] == (byte)'G' && bytes[1] == (byte)'I' && bytes[2] == (byte)'F'
            && bytes[3] == (byte)'8' && (bytes[4] == (byte)'7' || bytes[4] == (byte)'9') && bytes[5] == (byte)'a')
        {
            return "image/gif";
        }

        if (bytes.Length >= 12
            && bytes[0] == (byte)'R' && bytes[1] == (byte)'I' && bytes[2] == (byte)'F' && bytes[3] == (byte)'F'
            && bytes[8] == (byte)'W' && bytes[9] == (byte)'E' && bytes[10] == (byte)'B' && bytes[11] == (byte)'P')
        {
            return "image/webp";
        }

        if (bytes.Length >= 2 && bytes[0] == (byte)'B' && bytes[1] == (byte)'M')
        {
            return "image/bmp";
        }

        return null;
    }

    private static string NormalizeExtension(string extension)
    {
        string ext = (extension ?? string.Empty).Trim().ToLowerInvariant();
        if (ext.Length == 0)
        {
            return ext;
        }

        return ext.StartsWith('.') ? ext : "." + ext;
    }

    private static string ExtractDocumentText(byte[] bytes, string extension, string name)
    {
        try
        {
            return extension switch
            {
                ".pdf" => ExtractPdf(bytes, name),
                ".docx" => ExtractDocx(bytes, name),
                ".doc" => ExtractLegacyDoc(bytes),
                ".odt" => ExtractOdt(bytes, name),
                ".rtf" => ExtractRtf(bytes),
                ".html" or ".htm" => ExtractHtml(bytes),
                ".xml" => ExtractXmlText(bytes),
                _ => ReadPlainText(bytes, name),
            };
        }
        catch (AttachmentException)
        {
            throw;
        }
        catch (Exception ex)
        {
            throw new AttachmentException($"Could not read \"{name}\": {ex.Message}");
        }
    }

    private static string ExtractPdf(byte[] bytes, string name)
    {
        try
        {
            using PdfDocument document = PdfDocument.Open(bytes);
            var builder = new StringBuilder();
            foreach (Page page in document.GetPages())
            {
                string pageText = ContentOrderTextExtractor.GetText(page);
                if (!string.IsNullOrWhiteSpace(pageText))
                {
                    if (builder.Length > 0)
                    {
                        builder.Append("\n\n");
                    }

                    builder.Append(pageText);
                }
            }

            return builder.ToString();
        }
        catch (Exception ex)
        {
            throw new AttachmentException(
                $"Could not read PDF \"{name}\" (it may be encrypted, password-protected or damaged): {ex.Message}");
        }
    }

    private static string ExtractDocx(byte[] bytes, string name)
    {
        using var stream = new MemoryStream(bytes, writable: false);
        using var archive = new ZipArchive(stream, ZipArchiveMode.Read, leaveOpen: false);
        ZipArchiveEntry? entry = archive.GetEntry("word/document.xml");
        if (entry is null)
        {
            throw new AttachmentException($"\"{name}\" is not a valid DOCX file (word/document.xml is missing).");
        }

        using Stream xmlStream = entry.Open();
        XDocument document = XDocument.Load(xmlStream, LoadOptions.PreserveWhitespace);
        XNamespace w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
        var builder = new StringBuilder();
        foreach (XElement paragraph in document.Descendants(w + "p"))
        {
            foreach (XElement node in paragraph.Descendants())
            {
                if (node.Name == w + "t")
                {
                    builder.Append(node.Value);
                }
                else if (node.Name == w + "tab")
                {
                    builder.Append('\t');
                }
                else if (node.Name == w + "br" || node.Name == w + "cr")
                {
                    builder.Append('\n');
                }
            }

            builder.Append('\n');
        }

        return builder.ToString();
    }

    private static string ExtractOdt(byte[] bytes, string name)
    {
        using var stream = new MemoryStream(bytes, writable: false);
        using var archive = new ZipArchive(stream, ZipArchiveMode.Read, leaveOpen: false);
        ZipArchiveEntry? entry = archive.GetEntry("content.xml");
        if (entry is null)
        {
            throw new AttachmentException($"\"{name}\" is not a valid ODT file (content.xml is missing).");
        }

        using Stream xmlStream = entry.Open();
        XDocument document = XDocument.Load(xmlStream, LoadOptions.PreserveWhitespace);
        XNamespace textNs = "urn:oasis:names:tc:opendocument:xmlns:text:1.0";
        var builder = new StringBuilder();
        foreach (XElement paragraph in document.Descendants().Where(e =>
                     e.Name == textNs + "p" || e.Name == textNs + "h"))
        {
            AppendOdtInline(paragraph, builder);
            builder.Append('\n');
        }

        return builder.ToString();
    }

    private static readonly XNamespace OdtTextNs = "urn:oasis:names:tc:opendocument:xmlns:text:1.0";

    private static void AppendOdtInline(XElement element, StringBuilder builder)
    {
        foreach (XNode node in element.Nodes())
        {
            if (node is XText text)
            {
                builder.Append(text.Value);
            }
            else if (node is XElement child)
            {
                if (child.Name == OdtTextNs + "s")
                {
                    int count = int.TryParse((string?)child.Attribute(OdtTextNs + "c"), out int c) && c > 0 ? c : 1;
                    builder.Append(' ', count);
                }
                else if (child.Name == OdtTextNs + "tab")
                {
                    builder.Append('\t');
                }
                else if (child.Name == OdtTextNs + "line-break")
                {
                    builder.Append('\n');
                }
                else if (child.Name == OdtTextNs + "p" || child.Name == OdtTextNs + "h")
                {
                    // Nested paragraph inside a list/table cell: separate it.
                    builder.Append('\n');
                    AppendOdtInline(child, builder);
                    builder.Append('\n');
                }
                else
                {
                    AppendOdtInline(child, builder);
                }
            }
        }
    }

    private static string ExtractLegacyDoc(byte[] bytes)
    {
        // Word 97-2003 stores text as UTF-16LE in the WordDocument stream; older files use 8-bit
        // text. Collect readable runs from both views; this is intentionally forgiving.
        var builder = new StringBuilder();
        string unicode = Encoding.Unicode.GetString(bytes);
        foreach (string run in PrintableRuns(unicode, minLength: 6))
        {
            builder.Append(run).Append('\n');
        }

        string latin = Encoding.Latin1.GetString(bytes);
        foreach (string run in PrintableRuns(latin, minLength: 12))
        {
            // Skip runs that are only file-format noise (no letters or digits).
            if (run.Any(char.IsLetterOrDigit))
            {
                builder.Append(run).Append('\n');
            }
        }

        return builder.ToString();
    }

    private static IEnumerable<string> PrintableRuns(string value, int minLength)
    {
        var run = new StringBuilder();
        foreach (char ch in value)
        {
            bool printable = ch == '\r' || ch == '\n' || ch == '\t' || (ch >= 0x20 && ch != 0x7F && ch != 0xFFFD);
            if (printable)
            {
                run.Append(ch == '\r' ? '\n' : ch);
                continue;
            }

            if (run.Length >= minLength)
            {
                string candidate = run.ToString().Trim();
                if (IsMostlyText(candidate))
                {
                    yield return candidate;
                }
            }

            run.Clear();
        }

        if (run.Length >= minLength)
        {
            string candidate = run.ToString().Trim();
            if (IsMostlyText(candidate))
            {
                yield return candidate;
            }
        }
    }

    private static bool IsMostlyText(string value)
    {
        if (value.Length == 0)
        {
            return false;
        }

        int good = 0;
        int total = 0;
        foreach (char ch in value)
        {
            total++;
            if (char.IsLetterOrDigit(ch) || char.IsWhiteSpace(ch) || char.IsPunctuation(ch) || char.IsSymbol(ch))
            {
                good++;
            }
        }

        return total > 0 && good >= total * 0.9 && value.Any(char.IsLetterOrDigit);
    }

    private static readonly HashSet<string> RtfSkippedDestinations = new(StringComparer.Ordinal)
    {
        "fonttbl", "colortbl", "stylesheet", "info", "pict", "object",
        "header", "headerl", "headerr", "footer", "footerl", "footerr",
        "listtable", "listoverridetable", "revtbl", "rsidtbl", "generator",
        "xmlnstbl", "themedata", "colorschememapping", "latentstyles", "datastore",
        "filetbl", "pgdsctbl", "fldinst", "bkmkstart", "bkmkend",
    };

    private static string ExtractRtf(byte[] bytes)
    {
        // Small RTF reader: keeps document text, drops header/destination groups, and converts
        // the common control words (\par, \tab, \uN, \'hh, ...) to plain text.
        string rtf = Encoding.Latin1.GetString(bytes);
        var builder = new StringBuilder();
        var stack = new Stack<bool>();
        bool skip = false;
        bool atGroupStart = false;
        int i = 0;

        while (i < rtf.Length)
        {
            char c = rtf[i];
            if (c == '{')
            {
                stack.Push(skip);
                atGroupStart = true;
                i++;
                continue;
            }

            if (c == '}')
            {
                skip = stack.Count > 0 && stack.Pop();
                atGroupStart = false;
                i++;
                continue;
            }

            if (c == '\\')
            {
                i++;
                if (i >= rtf.Length)
                {
                    break;
                }

                char next = rtf[i];
                if (next is '{' or '}' or '\\')
                {
                    if (!skip)
                    {
                        builder.Append(next);
                    }

                    i++;
                    atGroupStart = false;
                    continue;
                }

                if (next == '*')
                {
                    if (atGroupStart)
                    {
                        skip = true;
                    }

                    i++;
                    atGroupStart = false;
                    continue;
                }

                if (next == '\'')
                {
                    if (i + 2 < rtf.Length
                        && byte.TryParse(rtf.AsSpan(i + 1, 2), System.Globalization.NumberStyles.HexNumber, System.Globalization.CultureInfo.InvariantCulture, out byte b)
                        && !skip)
                    {
                        builder.Append((char)b);
                    }

                    i += 3;
                    atGroupStart = false;
                    continue;
                }

                if (char.IsLetter(next))
                {
                    int start = i;
                    while (i < rtf.Length && char.IsLetter(rtf[i]))
                    {
                        i++;
                    }

                    string word = rtf[start..i];
                    int numberStart = i;
                    if (i < rtf.Length && rtf[i] == '-')
                    {
                        i++;
                    }

                    while (i < rtf.Length && char.IsDigit(rtf[i]))
                    {
                        i++;
                    }

                    bool hasNumber = i > numberStart;
                    int number = 0;
                    if (hasNumber)
                    {
                        int.TryParse(rtf.AsSpan(numberStart, i - numberStart), out number);
                    }

                    if (i < rtf.Length && rtf[i] == ' ')
                    {
                        i++;
                    }

                    if (atGroupStart && RtfSkippedDestinations.Contains(word))
                    {
                        skip = true;
                    }

                    atGroupStart = false;
                    if (skip)
                    {
                        continue;
                    }

                    switch (word)
                    {
                        case "par":
                        case "line":
                        case "sect":
                        case "page":
                        case "row":
                            builder.Append('\n');
                            break;
                        case "tab":
                            builder.Append('\t');
                            break;
                        case "emdash":
                            builder.Append('\u2014');
                            break;
                        case "endash":
                            builder.Append('\u2013');
                            break;
                        case "lquote":
                            builder.Append('\u2018');
                            break;
                        case "rquote":
                            builder.Append('\u2019');
                            break;
                        case "ldblquote":
                            builder.Append('\u201C');
                            break;
                        case "rdblquote":
                            builder.Append('\u201D');
                            break;
                        case "bullet":
                            builder.Append('\u2022');
                            break;
                        case "u" when hasNumber:
                            int code = number < 0 ? number + 65536 : number;
                            if (code is >= 0 and <= 0xFFFF)
                            {
                                builder.Append((char)code);
                            }

                            // \uN is followed by a fallback character for old readers; drop it.
                            if (i < rtf.Length && rtf[i] is not ('\\' or '{' or '}'))
                            {
                                i++;
                            }

                            break;
                    }

                    continue;
                }

                // Other control symbol (\~, \-, ...): ignore.
                i++;
                atGroupStart = false;
                continue;
            }

            if (c is '\r' or '\n')
            {
                i++;
                continue;
            }

            if (!skip)
            {
                builder.Append(c);
            }

            if (!char.IsWhiteSpace(c))
            {
                atGroupStart = false;
            }

            i++;
        }

        return builder.ToString();
    }

    private static string ExtractHtml(byte[] bytes)
    {
        string html = ReadPlainText(bytes, "HTML");
        html = Regex.Replace(html, @"<(script|style)\b[^>]*>.*?</\1>", " ", RegexOptions.Singleline | RegexOptions.IgnoreCase);
        html = Regex.Replace(html, @"<br\s*/?>", "\n", RegexOptions.IgnoreCase);
        html = Regex.Replace(html, @"</(p|div|li|tr|h[1-6])>", "\n", RegexOptions.IgnoreCase);
        html = Regex.Replace(html, @"<[^>]+>", " ");
        html = WebUtility.HtmlDecode(html);
        return Regex.Replace(html, @"[ \t]{2,}", " ");
    }

    private static string ExtractXmlText(byte[] bytes)
    {
        string xml = ReadPlainText(bytes, "XML");
        try
        {
            var document = XDocument.Parse(xml, LoadOptions.None);
            return document.Root?.Value ?? xml;
        }
        catch (Exception)
        {
            return xml;
        }
    }

    private static string ReadPlainText(byte[] bytes, string name)
    {
        try
        {
            using var stream = new MemoryStream(bytes, writable: false);
            using var reader = new StreamReader(stream, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false, throwOnInvalidBytes: false), detectEncodingFromByteOrderMarks: true);
            string text = reader.ReadToEnd();
            // A text file should not contain many NUL characters; if it does, it is probably binary.
            int nulCount = 0;
            foreach (char ch in text)
            {
                if (ch == '\0')
                {
                    nulCount++;
                }
            }

            if (nulCount > Math.Max(8, text.Length / 100))
            {
                throw new AttachmentException($"\"{name}\" does not look like a text file.");
            }

            return text;
        }
        catch (AttachmentException)
        {
            throw;
        }
        catch (Exception ex)
        {
            throw new AttachmentException($"Could not read \"{name}\": {ex.Message}");
        }
    }
}
