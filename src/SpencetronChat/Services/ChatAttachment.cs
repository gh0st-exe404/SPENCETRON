using System;

namespace SpencetronChat.Services;

/// <summary>What kind of file an attachment is: an image the model can see, or a document whose text is extracted.</summary>
public enum AttachmentKind
{
    Image,
    Document,
}

/// <summary>
/// One validated file ready to be sent with a chat message. Images keep their bytes (sent as
/// <c>image_url</c> data URLs); documents keep their extracted plain text (sent as text parts),
/// so every provider that accepts text can read them even when it has no file-upload endpoint.
/// </summary>
public sealed class ChatAttachment
{
    public required string FileName { get; init; }

    public required AttachmentKind Kind { get; init; }

    /// <summary>Image MIME type (<c>image/png</c>, ...) or the document's type (<c>application/pdf</c>, ...).</summary>
    public required string MediaType { get; init; }

    /// <summary>Original file size on disk, in bytes.</summary>
    public long SizeBytes { get; init; }

    /// <summary>True when the extracted document text was cut to fit the per-document limit.</summary>
    public bool WasTruncated { get; init; }

    /// <summary>Raw image bytes for <see cref="AttachmentKind.Image"/>; null for documents.</summary>
    public byte[]? ImageBytes { get; init; }

    /// <summary>Extracted plain text for <see cref="AttachmentKind.Document"/>; null for images.</summary>
    public string? DocumentText { get; init; }

    /// <summary>Readable size, e.g. "1.2 MB" or "340 KB".</summary>
    public string SizeText => FormatSize(SizeBytes);

    public static string FormatSize(long bytes)
    {
        if (bytes < 1024)
        {
            return $"{bytes} B";
        }

        double kb = bytes / 1024.0;
        if (kb < 1024)
        {
            return $"{kb:0.#} KB";
        }

        return $"{kb / 1024.0:0.##} MB";
    }
}

/// <summary>A user-facing problem with an attached file (too large, unsupported type, unreadable).</summary>
public sealed class AttachmentException : Exception
{
    public AttachmentException(string message) : base(message)
    {
    }
}
